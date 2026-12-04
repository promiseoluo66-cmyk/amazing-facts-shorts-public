"""Safe, one-shot GonkaRouter client for Stickman model evaluation.

This module never retries a request and never logs or returns credentials or raw
provider response bodies. Live model comparisons are deliberately separate from
the normal video pipeline.
"""
import json
import os
import time
import urllib.error
import urllib.request

# Prevent pytest from collecting the production client module itself.
__test__ = False

API_URL = "https://hskyauefqcgbvgvxkluj.supabase.co/functions/v1/gonka/chat/completions"
REQUEST_TIMEOUT_SECONDS = 60
MAX_RESPONSE_BYTES = 128 * 1024
MAX_TOKENS = 32

CANDIDATE_MODELS = (
    "deepseek-ai/DeepSeek-V4-Flash-0731",
    "zai-org/GLM-5.3-Flash",
)

SYSTEM_PROMPT = (
    "Return exactly one JSON object and no markdown or extra text. "
    'The object must be {"ok":true}.'
)
USER_PROMPT = "Return the required JSON object now."


def _usage_summary(payload):
    """Return only safe numeric token counters supplied by the provider."""
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    summary = {}
    for source, target in (
        ("prompt_tokens", "prompt_tokens"),
        ("completion_tokens", "completion_tokens"),
        ("total_tokens", "total_tokens"),
    ):
        value = usage.get(source)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            summary[target] = value
    return summary or None


def _message_content(payload):
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text", ""), str)
        ]
        return "".join(parts)
    return None


def _timeout_reason(exc):
    """Return whether an urllib error wraps a socket/operation timeout."""
    reason = getattr(exc, "reason", None)
    import socket
    return isinstance(reason, (TimeoutError, socket.timeout))


def _http_error_label(status):
    """Map HTTP status to a conservative, non-sensitive diagnostic label."""
    if status == 401:
        return "authentication_failed"
    if status == 403:
        return "permission_denied"
    if status == 404:
        return "endpoint_or_model_not_found"
    if status == 408:
        return "provider_request_timeout"
    if status in (400, 422):
        return "request_rejected"
    if status == 429:
        return "rate_limited_or_quota_exceeded"
    if 500 <= status <= 599:
        return "provider_server_error"
    return "http_error"


def test_model(model, api_key):
    """Make exactly one POST request and return sanitized phase-aware diagnostics.

    DNS, TCP, TLS and waiting for response headers are reported together because
    urllib's urlopen does not expose reliable timings for those individual phases.
    """
    import socket

    if model not in CANDIDATE_MODELS:
        raise ValueError("Model is not in the approved candidate list")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("GONKA_API_KEY is missing")

    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_PROMPT},
        ],
        "temperature": 0,
        "max_tokens": MAX_TOKENS,
    }, separators=(",", ":")).encode("utf-8")

    request = urllib.request.Request(
        API_URL,
        data=body,
        headers={
            "Authorization": "Bearer " + api_key.strip(),
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )

    started = time.monotonic()
    status = None
    usage = None
    response_valid = False
    error = None
    failure_phase = None
    response_headers_ms = None
    response_body_ms = None
    response = None
    raw = None

    headers_started = time.monotonic()
    try:
        response = urllib.request.urlopen(
            request, timeout=REQUEST_TIMEOUT_SECONDS
        )
        response_headers_ms = round((time.monotonic() - headers_started) * 1000)
    except urllib.error.HTTPError as exc:
        response_headers_ms = round((time.monotonic() - headers_started) * 1000)
        status = int(exc.code)
        error = _http_error_label(status)
        failure_phase = "response_headers"
    except urllib.error.URLError as exc:
        response_headers_ms = round((time.monotonic() - headers_started) * 1000)
        error = "response_headers_timeout" if _timeout_reason(exc) else "network_error"
        failure_phase = "response_headers"
    except (TimeoutError, socket.timeout):
        response_headers_ms = round((time.monotonic() - headers_started) * 1000)
        error = "response_headers_timeout"
        failure_phase = "response_headers"
    except Exception as exc:
        response_headers_ms = round((time.monotonic() - headers_started) * 1000)
        error = "client_error_" + type(exc).__name__
        failure_phase = "response_headers"

    if response is not None:
        try:
            with response:
                status = int(response.status)
                body_started = time.monotonic()
                try:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                    response_body_ms = round((time.monotonic() - body_started) * 1000)
                except (TimeoutError, socket.timeout):
                    response_body_ms = round((time.monotonic() - body_started) * 1000)
                    error = "response_body_timeout"
                    failure_phase = "response_body"
                except urllib.error.URLError as exc:
                    response_body_ms = round((time.monotonic() - body_started) * 1000)
                    error = (
                        "response_body_timeout"
                        if _timeout_reason(exc) else "response_body_network_error"
                    )
                    failure_phase = "response_body"
                except Exception as exc:
                    response_body_ms = round((time.monotonic() - body_started) * 1000)
                    error = "response_body_error_" + type(exc).__name__
                    failure_phase = "response_body"
        except Exception as exc:
            if error is None:
                error = "response_close_error_" + type(exc).__name__
                failure_phase = "response_body"

    if raw is not None and error is None:
        if len(raw) > MAX_RESPONSE_BYTES:
            error = "response_too_large"
            failure_phase = "response_validation"
        else:
            try:
                envelope = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                error = "invalid_response_json"
                failure_phase = "response_validation"
            else:
                if not isinstance(envelope, dict):
                    error = "invalid_response_envelope"
                    failure_phase = "response_validation"
                else:
                    usage = _usage_summary(envelope)
                    content = _message_content(envelope)
                    if content is None:
                        error = "missing_model_content"
                        failure_phase = "response_validation"
                    else:
                        try:
                            result = json.loads(content)
                        except (json.JSONDecodeError, TypeError):
                            error = "invalid_model_json"
                            failure_phase = "response_validation"
                        else:
                            response_valid = (
                                isinstance(result, dict) and result.get("ok") is True
                            )
                            if not response_valid:
                                error = "unexpected_model_output"
                                failure_phase = "response_validation"

    elapsed_ms = round((time.monotonic() - started) * 1000)
    accepted = status is not None and 200 <= status < 300

    return {
        "model": model,
        "accepted": accepted,
        "http_status": status,
        "latency_ms": elapsed_ms,
        "response_headers_ms": response_headers_ms,
        "response_body_ms": response_body_ms,
        "failure_phase": failure_phase,
        "response_valid": response_valid,
        "usage": usage,
        "error": error,
    }

def run_comparison(api_key=None):
    """Run one request for each candidate, sequentially, with no retries."""
    key = api_key if api_key is not None else os.environ.get("GONKA_API_KEY", "")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("GONKA_API_KEY is missing")

    results = []
    for model in CANDIDATE_MODELS:
        results.append(test_model(model, key))
    return {
        "diagnostic": "stickman_gonka_model_comparison",
        "request_policy": "exactly_one_request_per_model_no_retries",
        "results": results,
    }

def main():
    """CLI entry point for the manual GitHub Actions comparison."""
    try:
        report = run_comparison()
    except ValueError:
        # Keep the diagnostic output free of environment values and secrets.
        print(json.dumps({
            "diagnostic": "stickman_gonka_model_comparison",
            "completed": False,
            "error": "configuration_error",
        }, sort_keys=True))
        return 2

    report["completed"] = True
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
