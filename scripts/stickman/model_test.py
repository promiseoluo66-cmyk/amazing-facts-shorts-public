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


def test_model(model, api_key):
    """Make exactly one POST request for one allow-listed model.

    A returned result contains diagnostics only; provider error bodies and
    generated content are intentionally discarded.
    """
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

    try:
        with urllib.request.urlopen(
            request, timeout=REQUEST_TIMEOUT_SECONDS
        ) as response:
            status = int(response.status)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            error = "response_too_large"
        else:
            try:
                envelope = json.loads(raw.decode("utf-8"))
                if isinstance(envelope, dict):
                    usage = _usage_summary(envelope)
                    content = _message_content(envelope)
                    if content is not None:
                        try:
                            result = json.loads(content)
                            response_valid = (
                                isinstance(result, dict) and result.get("ok") is True
                            )
                        except (json.JSONDecodeError, TypeError):
                            response_valid = False
                else:
                    error = "invalid_response_envelope"
            except (UnicodeDecodeError, json.JSONDecodeError):
                error = "invalid_response_json"
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        error = "http_error"
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        error = "network_timeout" if isinstance(reason, TimeoutError) else "network_error"
    except TimeoutError:
        error = "network_timeout"
    except Exception as exc:
        # Exception type only: never include potentially sensitive exception text.
        error = "client_error_" + type(exc).__name__

    elapsed_ms = round((time.monotonic() - started) * 1000)
    accepted = status is not None and 200 <= status < 300
    if accepted and not response_valid and error is None:
        error = "unexpected_model_output"

    return {
        "model": model,
        "accepted": accepted,
        "http_status": status,
        "latency_ms": elapsed_ms,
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
