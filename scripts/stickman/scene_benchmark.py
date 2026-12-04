"""One-shot, schema-level scene-planning benchmark for the Stickman Engine.

Makes exactly one request per allow-listed model. Uses a fixed synthetic script,
validates generated plans with the production validator, and never writes videos
or stores raw model output.
"""
import argparse
import hashlib
import json
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

from scripts.stickman.model_test import API_URL, CANDIDATE_MODELS, REQUEST_TIMEOUT_SECONDS, MAX_RESPONSE_BYTES
from scripts.stickman.validate import (
    _load_json_bytes,
    validate_scene_plan,
    SceneValidationError,
)

__test__ = False
MAX_TOKENS = 2600
SCRIPT = {
    "title": "How an octopus breathes underwater",
    "narration": (
        "An octopus lives underwater. Water flows over its gills. "
        "The gills take oxygen from the water. Blood carries oxygen around its body. "
        "An octopus has three hearts. Two hearts pump blood to the gills. "
        "The third heart sends blood to the rest of the body."
    ),
    "scenes": [
        {"text": "An octopus lives underwater.", "visual": "An octopus in the ocean."},
        {"text": "Water flows over its gills.", "visual": "Water moves past the gills."},
        {"text": "The gills take oxygen from the water.", "visual": "Oxygen enters the gills."},
        {"text": "Blood carries oxygen around its body.", "visual": "Blood carries oxygen through the body."},
        {"text": "An octopus has three hearts.", "visual": "Show three hearts."},
        {"text": "Two hearts pump blood to the gills.", "visual": "Two hearts connect to gills."},
        {"text": "The third heart sends blood to the rest of the body.", "visual": "One heart connects to the body."}
    ]
}

def _script_bytes():
    return json.dumps(SCRIPT, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

def _extract_content(payload):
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
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text", ""), str))
    return None

def _usage(payload):
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    out = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            out[key] = value
    return out or None

def _score(plan):
    scenes = plan["scenes"]
    props = sum(len(s["props"]) for s in scenes)
    connectors = sum(len(s["connectors"]) for s in scenes)
    characters = sum(len(s["characters"]) for s in scenes)
    diversity = len({(s["background"], s["layout"], s["camera"], s["motion"]) for s in scenes})
    return {
        "scene_count": len(scenes),
        "all_scenes_have_visual_elements": all(s["characters"] or s["props"] or s["connectors"] for s in scenes),
        "distinct_scene_designs": diversity,
        "total_characters": characters,
        "total_props": props,
        "total_connectors": connectors,
        "visual_richness_score": min(100, round(
            25 * sum(bool(s["characters"]) for s in scenes) / len(scenes)
            + 35 * sum(bool(s["props"]) for s in scenes) / len(scenes)
            + 20 * sum(bool(s["connectors"]) for s in scenes) / len(scenes)
            + 20 * diversity / len(scenes)
        )),
    }

def _timeout_reason(exc):
    """Return whether an urllib error wraps a socket/operation timeout."""
    reason = getattr(exc, "reason", None)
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


MAX_HTTP_ERROR_BODY_BYTES = 4096
MAX_PROVIDER_ERROR_FIELD_CHARS = 240


def _safe_provider_text(value, api_key):
    """Return a short provider diagnostic with credential-like values redacted."""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    key = api_key.strip() if isinstance(api_key, str) else ""
    if key:
        text = text.replace(key, "[REDACTED]")
    import re
    text = re.sub(
        r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+",
        r"\1[REDACTED]", text,
    )
    text = re.sub(
        r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}",
        r"\1[REDACTED]", text,
    )
    text = re.sub(
        r"(?i)((?:api[_ -]?key|access[_ -]?token|secret)\s*[:=]\s*)[^\s,;]+",
        r"\1[REDACTED]", text,
    )
    return text[:MAX_PROVIDER_ERROR_FIELD_CHARS]


def _header_value(headers, names):
    """Read one allow-listed response header, regardless of header casing."""
    if headers is None:
        return None
    for name in names:
        value = headers.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _request_id(headers):
    """Extract a bounded, printable request/correlation ID without logging arbitrary headers."""
    value = _header_value(headers, (
        "X-Request-Id", "Request-Id", "X-Correlation-Id", "CF-Ray",
    ))
    if not isinstance(value, str):
        return None
    import re
    if not value or len(value) > 128 or not re.fullmatch(r"[A-Za-z0-9._:-]+", value):
        return None
    return value


def _provider_error_details(raw, api_key):
    """Parse bounded common gateway error shapes; never retain raw response bodies."""
    if not isinstance(raw, bytes) or len(raw) > MAX_HTTP_ERROR_BODY_BYTES:
        return {"provider_error_format": "oversized_or_unavailable"}
    if not raw:
        return {"provider_error_format": "empty"}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"provider_error_format": "non_json"}
    if not isinstance(payload, dict):
        return {"provider_error_format": "json_non_object"}

    error_obj = payload.get("error")
    if isinstance(error_obj, dict):
        source = error_obj
        fmt = "json_error_object"
    elif isinstance(error_obj, str):
        source = {"message": error_obj}
        fmt = "json_error_string"
    else:
        # A generic top-level "message" is often an HTML/gateway wrapper and
        # may contain untrusted request data. Only trust a structured error.
        structured = any(
            isinstance(payload.get(name), (str, int))
            for name in ("code", "type", "detail", "error_description")
        )
        source = payload if structured else {}
        fmt = "json_top_level" if structured else "json_unstructured"

    fields = (
        ("code", "provider_error_code"),
        ("type", "provider_error_type"),
        ("message", "provider_error_message"),
        ("detail", "provider_error_message"),
        ("error_description", "provider_error_message"),
    )
    details = {"provider_error_format": fmt}
    for source_name, target in fields:
        if target in details:
            continue
        value = _safe_provider_text(source.get(source_name), api_key)
        if value is not None:
            details[target] = value
    return details


def evaluate_one(model, api_key):
    """Make one request and return a sanitized, phase-aware result."""
    if model not in CANDIDATE_MODELS:
        raise ValueError("Model is not approved")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("GONKA_API_KEY is missing")

    script_raw = _script_bytes()
    script_hash = hashlib.sha256(script_raw).hexdigest()
    schema = _load_json_bytes(
        Path("scripts/stickman/scene.schema.json").read_bytes(),
        "scene schema",
    )
    system = (
        "You are a visual scene planner. Return ONLY one JSON object matching the supplied JSON Schema. "
        "Do not add narration, captions, text, facts, keys, or commentary. Create exactly 7 scenes, "
        "one per approved script scene, preserving indices 0 through 6. Use only schema enum values. "
        "Choose meaningful visual elements that illustrate each supplied visual description. "
        "Never invent factual content. Use the exact source_script_sha256 provided."
    )
    user = json.dumps({
        "schema": schema,
        "approved_script": SCRIPT,
        "source_script_sha256": script_hash,
        "required_output": {
            "schema_version": 1,
            "source_script_sha256": script_hash,
            "scenes": "exactly seven schema-valid scene objects",
        },
    }, ensure_ascii=False, separators=(",", ":"))
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0,
        "max_tokens": MAX_TOKENS,
    }, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(API_URL, data=body, headers={
        "Authorization": "Bearer " + api_key.strip(),
        "Content-Type": "application/json",
        "Accept": "application/json",
        # Identify this application honestly; do not impersonate a browser.
        "User-Agent": "AmazingFactsStickmanEngine/1.0",
    }, method="POST")

    started = time.monotonic()
    status, error, usage = None, None, None
    failure_phase = None
    response_headers_ms = None
    response_body_ms = None
    schema_valid = False
    script_binding_valid = False
    metrics = None
    response = None
    raw = None
    request_id = None
    provider_error = {}
    provider_content_type = None
    provider_server = None

    # urllib's urlopen includes DNS, connection, TLS and waiting for response
    # headers. It cannot reliably separate those sub-phases, so report them
    # together rather than incorrectly labelling this a pure connect timeout.
    headers_started = time.monotonic()
    try:
        response = urllib.request.urlopen(
            request, timeout=REQUEST_TIMEOUT_SECONDS
        )
        response_headers_ms = round((time.monotonic() - headers_started) * 1000)
    except urllib.error.HTTPError as exc:
        response_headers_ms = round((time.monotonic() - headers_started) * 1000)
        status = int(exc.code)
        request_id = _request_id(exc.headers)
        provider_content_type = _safe_provider_text(
            _header_value(exc.headers, ("Content-Type",)), api_key
        )
        provider_server = _safe_provider_text(
            _header_value(exc.headers, ("Server",)), api_key
        )
        try:
            error_body = exc.read(MAX_HTTP_ERROR_BODY_BYTES + 1)
            provider_error = _provider_error_details(error_body, api_key)
        except Exception:
            provider_error = {"provider_error_format": "unreadable"}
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
        error = "benchmark_error_" + type(exc).__name__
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
                envelope = _load_json_bytes(raw, "provider response")
            except SceneValidationError:
                error = "invalid_response_json"
                failure_phase = "response_validation"
            else:
                if not isinstance(envelope, dict):
                    error = "invalid_response_envelope"
                    failure_phase = "response_validation"
                else:
                    usage = _usage(envelope)
                    content = _extract_content(envelope)
                    if content is None:
                        error = "missing_model_content"
                        failure_phase = "response_validation"
                    else:
                        try:
                            plan_raw = content.encode("utf-8")
                            plan = _load_json_bytes(plan_raw, "generated scene plan")
                            validate_scene_plan(plan, SCRIPT, script_hash)
                            schema_valid = True
                            script_binding_valid = (
                                plan.get("source_script_sha256") == script_hash
                            )
                            metrics = _score(plan)
                        except (UnicodeEncodeError, SceneValidationError, ValueError):
                            error = "scene_plan_validation_failed"
                            failure_phase = "response_validation"

    elapsed_ms = round((time.monotonic() - started) * 1000)
    http_accepted = status is not None and 200 <= status < 300
    passed = (
        http_accepted
        and schema_valid
        and script_binding_valid
        and metrics is not None
        and error is None
    )
    return {
        "model": model,
        "http_status": status,
        "accepted": http_accepted,
        "passed": passed,
        "latency_ms": elapsed_ms,
        "response_headers_ms": response_headers_ms,
        "response_body_ms": response_body_ms,
        "failure_phase": failure_phase,
        "schema_valid": schema_valid,
        "approved_script_binding_valid": script_binding_valid,
        "metrics": metrics,
        "usage": usage,
        "error": error,
        "request_id": request_id,
        "provider_content_type": provider_content_type,
        "provider_server": provider_server,
        **provider_error,
    }

def run_benchmark(api_key=None):
    """Run one scene-planning request per approved model, with no retries."""
    key = api_key if api_key is not None else os.environ.get("GONKA_API_KEY", "")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("GONKA_API_KEY is missing")
    return {
        "diagnostic": "stickman_scene_planning_benchmark",
        "request_policy": "exactly_one_request_per_model_no_retries",
        "benchmark_script": "fixed_octopus_breathing_7_scene_v1",
        "expected_models": list(CANDIDATE_MODELS),
        "results": [evaluate_one(model, key) for model in CANDIDATE_MODELS],
    }


def _all_candidates_passed(report):
    """Require one successful, validated result for each approved model in order."""
    results = report.get("results")
    if not isinstance(results, list) or len(results) != len(CANDIDATE_MODELS):
        return False
    if [item.get("model") if isinstance(item, dict) else None for item in results] != list(CANDIDATE_MODELS):
        return False
    return all(item.get("passed") is True for item in results)


def _write_report(report_path, report):
    """Persist only the sanitized JSON report; never persist raw model output."""
    target = Path(report_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(
        json.dumps(report, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)


def main(argv=None):
    """CLI entry point used by the manual-only GitHub Actions workflow."""
    parser = argparse.ArgumentParser(description="Run the Stickman scene-planning benchmark.")
    parser.add_argument(
        "--report-path",
        default="benchmark-report.json",
        help="Path for the sanitized JSON report (default: benchmark-report.json).",
    )
    args = parser.parse_args(argv)

    try:
        report = run_benchmark()
        report["completed"] = True
        report["all_candidates_passed"] = _all_candidates_passed(report)
    except ValueError:
        # Keep diagnostics free of environment values, credentials and exception text.
        report = {
            "diagnostic": "stickman_scene_planning_benchmark",
            "request_policy": "exactly_one_request_per_model_no_retries",
            "expected_models": list(CANDIDATE_MODELS),
            "results": [],
            "completed": False,
            "all_candidates_passed": False,
            "error": "configuration_error",
        }

    try:
        _write_report(args.report_path, report)
    except OSError:
        print(json.dumps({
            "diagnostic": "stickman_scene_planning_benchmark",
            "completed": report.get("completed", False),
            "all_candidates_passed": False,
            "error": "report_write_failed",
        }, sort_keys=True))
        return 2

    print(json.dumps(report, sort_keys=True))
    return 0 if report["all_candidates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
