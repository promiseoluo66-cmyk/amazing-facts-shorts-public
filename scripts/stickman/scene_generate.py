"""Low-token visual scene generation for Stickman Engine V2.

The model selects creative scene choices only. Python supplies geometry and
expands those choices into the existing version-1 production scene contract.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError

from scripts.stickman.model_test import API_URL, CANDIDATE_MODELS, MAX_RESPONSE_BYTES
from scripts.stickman.schema import load_scene_schema
from scripts.stickman.validate import (
    MAX_SCRIPT_BYTES,
    SceneValidationError,
    validate_scene_plan,
)

ALLOWED_MODELS = tuple(CANDIDATE_MODELS)
MAX_COMPLETION_TOKENS = 1200
TIMEOUT_SECONDS = 60
MAX_RESPONSE_BYTES_V2 = min(MAX_RESPONSE_BYTES, 64 * 1024)
MAX_SCENE_TEXT_CHARS = 500
MAX_VISUAL_HINT_CHARS = 350
MAX_USER_PROMPT_BYTES = 16 * 1024

_LAYOUT_PROP_POSITIONS = {
    "center": [(0.50, 0.48), (0.30, 0.48), (0.70, 0.48)],
    "left_right": [(0.32, 0.50), (0.50, 0.50), (0.68, 0.50)],
    "top_bottom": [(0.50, 0.35), (0.30, 0.42), (0.70, 0.42)],
    "top_focus": [(0.50, 0.30), (0.32, 0.42), (0.68, 0.42)],
    "bottom_focus": [(0.50, 0.70), (0.32, 0.58), (0.68, 0.58)],
    "diagram": [(0.25, 0.45), (0.50, 0.45), (0.75, 0.45)],
    "wide": [(0.20, 0.52), (0.50, 0.52), (0.80, 0.52)],
}
_LAYOUT_ACTOR_POSITION = {
    "center": (0.50, 0.82),
    "left_right": (0.82, 0.72),
    "top_bottom": (0.50, 0.82),
    "top_focus": (0.50, 0.82),
    "bottom_focus": (0.50, 0.20),
    "diagram": (0.50, 0.86),
    "wide": (0.50, 0.84),
}


def _decision_schema(scene_count):
    """Build a small model-facing schema from the production enum allow-lists."""
    production = load_scene_schema()["$defs"]
    enum = lambda section, field: production[section]["properties"][field]["enum"]
    scene = {
        "type": "object",
        "additionalProperties": False,
        "required": ["i", "bg", "l", "c", "m", "a", "pose", "face", "p", "x"],
        "properties": {
            "i": {"type": "integer", "minimum": 0, "maximum": scene_count - 1},
            "bg": {"type": "string", "enum": enum("scene", "background")},
            "l": {"type": "string", "enum": enum("scene", "layout")},
            "c": {"type": "string", "enum": enum("scene", "camera")},
            "m": {"type": "string", "enum": enum("scene", "motion")},
            "a": {"type": "boolean"},
            "pose": {"type": "string", "enum": enum("character", "pose")},
            "face": {"type": "string", "enum": enum("character", "expression")},
            "p": {
                "type": "array", "maxItems": 3, "uniqueItems": True,
                "items": {"type": "string", "enum": enum("prop", "kind")},
            },
            "x": {
                "type": "array", "maxItems": 2,
                "items": {"type": "string", "enum": enum("connector", "kind")},
            },
        },
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["scenes"],
        "properties": {
            "scenes": {
                "type": "array", "minItems": scene_count, "maxItems": scene_count,
                "items": scene,
            }
        },
    }


def build_request_payload(approved_script, model):
    """Create a compact, bounded model request; no narration-wide duplicate."""
    if model not in ALLOWED_MODELS:
        raise ValueError("Model is not allow-listed")
    scenes = approved_script.get("scenes") if isinstance(approved_script, dict) else None
    if not isinstance(scenes, list) or not 7 <= len(scenes) <= 9:
        raise SceneValidationError("Approved script must contain 7 to 9 scenes")
    compact_scenes = []
    narration = approved_script.get("narration")
    if not isinstance(narration, str) or not narration.strip():
        raise SceneValidationError("Approved script narration is missing")
    scene_texts = []
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            raise SceneValidationError("Approved script scene is invalid")
        text, visual = scene.get("text"), scene.get("visual")
        if not isinstance(text, str) or not text.strip() or not isinstance(visual, str) or not visual.strip():
            raise SceneValidationError("Approved script scene text or visual hint is missing")
        if len(text) > MAX_SCENE_TEXT_CHARS:
            raise SceneValidationError("Approved script scene text exceeds the prompt limit")
        if len(visual) > MAX_VISUAL_HINT_CHARS:
            raise SceneValidationError("Approved script visual hint exceeds the prompt limit")
        scene_texts.append(text.strip())
        compact_scenes.append({"i": index, "t": text.strip(), "v": visual.strip()})
    if " ".join(scene_texts) != narration.strip():
        raise SceneValidationError("Approved script scene text does not match narration")
    system = (
        "Plan visuals for a vertical stickman explainer. Return only compact JSON matching "
        "decision_schema. For every scene choose a fitting background, layout, camera, "
        "motion, optional actor pose/expression, up to 3 listed props and up to 2 connector "
        "types. Use the script sentence and visual hint to make distinct, meaningful choices. "
        "Never add facts, narration, captions, labels, or extra keys. Preserve every index."
    )
    user = json.dumps({
        "scenes": compact_scenes,
        "decision_schema": _decision_schema(len(scenes)),
    }, ensure_ascii=False, separators=(",", ":"))
    if len(user.encode("utf-8")) > MAX_USER_PROMPT_BYTES:
        raise SceneValidationError("Compact scene prompt exceeds the byte limit")
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0,
        "max_tokens": MAX_COMPLETION_TOKENS,
    }


def _strict_json_loads(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def reject_constant(_value):
        raise ValueError("non_standard_json_number")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant)


def _scene_positions(layout, count):
    return _LAYOUT_PROP_POSITIONS[layout][:count]


def _valid_sha256(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def materialize_scene_plan(decisions, approved_script, script_sha256):
    """Validate compact AI choices, expand geometry, then apply production validation."""
    scenes_in = approved_script.get("scenes") if isinstance(approved_script, dict) else None
    if not isinstance(scenes_in, list) or not 7 <= len(scenes_in) <= 9:
        raise SceneValidationError("Approved script must contain 7 to 9 scenes")
    if not _valid_sha256(script_sha256):
        raise SceneValidationError("Approved script SHA-256 is invalid")
    if (
        not isinstance(decisions, dict)
        or not isinstance(decisions.get("scenes"), list)
        or len(decisions["scenes"]) != len(scenes_in)
    ):
        raise SceneValidationError("Expected exactly one decision for every approved scene")
    schema = _decision_schema(len(scenes_in))
    try:
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(decisions)
    except (ValidationError, ValueError, TypeError) as exc:
        raise SceneValidationError("Compact scene decisions failed schema validation") from exc

    choices = decisions["scenes"]
    expected = list(range(len(scenes_in)))
    indices = [choice["i"] for choice in choices]
    if indices != expected:
        raise SceneValidationError("Compact scene decision indices must match approved script order")

    expanded = []
    for choice in choices:
        layout = choice["l"]
        positions = _scene_positions(layout, len(choice["p"]))
        props = [
            {"kind": kind, "x": point[0], "y": point[1], "scale": 0.9}
            for kind, point in zip(choice["p"], positions)
        ]
        if len(choice["x"]) > max(0, len(choice["p"]) - 1):
            raise SceneValidationError("Connector count exceeds available prop links")
        connectors = []
        for connector_index, kind in enumerate(choice["x"]):
            start, end = positions[connector_index], positions[connector_index + 1]
            connectors.append({
                "kind": kind,
                "from_x": start[0], "from_y": start[1],
                "to_x": end[0], "to_y": end[1],
                "color": "accent",
            })
        characters = []
        if choice["a"]:
            x, y = _LAYOUT_ACTOR_POSITION[layout]
            characters.append({
                "pose": choice["pose"],
                "expression": choice["face"],
                "x": x, "y": y, "scale": 0.9,
                "facing": "left" if layout == "left_right" else "right",
            })
        if not characters and not props:
            raise SceneValidationError("Every scene must contain a visible character or prop")
        expanded.append({
            "script_scene_index": choice["i"],
            "background": choice["bg"],
            "layout": layout,
            "camera": choice["c"],
            "motion": choice["m"],
            "characters": characters,
            "props": props,
            "connectors": connectors,
        })

    plan = {
        "schema_version": 1,
        "source_script_sha256": script_sha256,
        "scenes": expanded,
    }
    validate_scene_plan(plan, approved_script, script_sha256)
    return plan


def _normalize_model_json(content):
    """Remove only a single, complete Markdown JSON fence; never repair JSON."""
    stripped = content.strip()
    match = re.fullmatch(
        r"\`\`\`(?:json)?[ \t]*\r?\n(.*?)\r?\n\`\`\`",
        stripped,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return match.group(1).strip() if match else stripped


def _validation_path(parts):
    path = "$"
    for part in parts:
        path += "[%s]" % part if isinstance(part, int) else "." + str(part)
    return path


def _decision_diagnostic(exc):
    """Return bounded structural diagnostics; never include model text."""
    cause = exc.__cause__ if isinstance(exc, SceneValidationError) else exc
    if isinstance(cause, json.JSONDecodeError):
        return {
            "stage": "json_parse",
            "reason": "malformed_json",
            "line": cause.lineno,
            "column": cause.colno,
        }
    if isinstance(cause, ValueError):
        reason = str(cause)
        if reason in ("duplicate_json_key", "non_standard_json_number"):
            return {"stage": "json_parse", "reason": reason}
    if isinstance(cause, ValidationError):
        return {
            "stage": "compact_schema",
            "reason": "schema_violation",
            "path": _validation_path(cause.absolute_path),
            "rule": str(cause.validator)[:40],
        }
    if isinstance(exc, SceneValidationError):
        safe_reasons = {
            "Expected exactly one decision for every approved scene": "scene_count_mismatch",
            "Compact scene decisions failed schema validation": "compact_schema_violation",
            "Compact scene decision indices must match approved script order": "scene_order_mismatch",
            "Connector count exceeds available prop links": "connector_count_exceeds_links",
            "Every scene must contain a visible character or prop": "scene_has_no_visual",
            "Approved script SHA-256 is invalid": "invalid_script_hash",
        }
        return {
            "stage": "scene_semantics",
            "reason": safe_reasons.get(str(exc), "scene_invariant_failed"),
        }
    return {"stage": "model_decision_processing", "reason": "invalid_decision_structure"}


def _extract_content(envelope):
    choices = envelope.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None, None
    choice = choices[0]
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content
            if isinstance(part, dict) and isinstance(part.get("text", ""), str)
        )
    finish = choice.get("finish_reason")
    return (content if isinstance(content, str) else None,
            finish if isinstance(finish, str) else None)


def _usage(envelope):
    usage = envelope.get("usage")
    if not isinstance(usage, dict):
        return None
    safe = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            safe[key] = value
    return safe or None


def _safe_request_id(headers):
    """Keep only a short, printable provider request ID."""
    if headers is None:
        return None
    value = headers.get("X-Request-Id") or headers.get("Request-Id")
    if not isinstance(value, str) or len(value) > 128:
        return None
    import re
    return value if re.fullmatch(r"[A-Za-z0-9._:-]+", value) else None


def _safe_retry_after(headers):
    """Return a bounded numeric Retry-After value; never echo arbitrary headers."""
    if headers is None:
        return None
    value = headers.get("Retry-After")
    if not isinstance(value, str) or not value.isdigit():
        return None
    seconds = int(value)
    return seconds if 0 <= seconds <= 86400 else None


def _http_error_category(status):
    """Classify HTTP failures without guessing their precise account cause."""
    if status in (401, 403):
        return "authentication_or_access"
    if status == 402:
        return "account_or_billing_state"
    if status == 429:
        return "rate_or_capacity_limit"
    if status is not None and 500 <= status <= 599:
        return "provider_or_upstream"
    return "http_error"


def _safe_provider_error_code(raw):
    """Extract only a short machine-readable provider error code."""
    if not isinstance(raw, bytes) or not raw or len(raw) > 4096:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if isinstance(error, dict):
        value = error.get("code") or error.get("type")
    elif isinstance(error, str):
        value = error
    else:
        value = payload.get("code")
    if not isinstance(value, str) or len(value) > 64:
        return None
    import re
    return value if re.fullmatch(r"[A-Za-z0-9_.-]+", value) else None


def generate_scene_plan(approved_script, script_sha256, api_key=None, model=None, require_exact_model=False):
    """Make one request; optionally disable router fallback and verify model identity."""
    if not _valid_sha256(script_sha256):
        raise ValueError("Approved script SHA-256 is invalid")
    model = model or os.environ.get("STICKMAN_MODEL", "")
    if model not in ALLOWED_MODELS:
        raise ValueError("STICKMAN_MODEL must be an allow-listed model")
    key = api_key if api_key is not None else os.environ.get("GONKA_API_KEY", "")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("GONKA_API_KEY is missing")
    payload = build_request_payload(approved_script, model)
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {
        "Authorization": "Bearer " + key.strip(),
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    # Keep the previously working production proxy request headers. Exact-model
    # comparison is enforced by checking the served model in the response below.
    request = urllib.request.Request(
        API_URL, data=body, headers=headers, method="POST"
    )
    started = time.monotonic()
    status, error, finish_reason, usage = None, None, None, None
    failure_stage = "opening_connection_or_waiting_for_headers"
    plan = None
    decision_diagnostic = None
    content = None
    served_model = None
    request_id = None
    retry_after_seconds = None
    http_error_category = None
    provider_error_code = None
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            status = int(response.status)
            request_id = _safe_request_id(response.headers)
            retry_after_seconds = _safe_retry_after(response.headers)
            failure_stage = "reading_response_body"
            raw = response.read(MAX_RESPONSE_BYTES_V2 + 1)
        failure_stage = "parsing_provider_response"
        if len(raw) > MAX_RESPONSE_BYTES_V2:
            error = "response_too_large"
        else:
            envelope = _strict_json_loads(raw.decode("utf-8"))
            if not isinstance(envelope, dict):
                error = "invalid_provider_envelope"
            else:
                content, finish_reason = _extract_content(envelope)
                usage = _usage(envelope)
                response_model = envelope.get("model")
                if isinstance(response_model, str) and response_model:
                    served_model = response_model[:160]
                if status < 200 or status >= 300:
                    error = "http_error"
                elif require_exact_model and served_model != model:
                    error = "unexpected_served_model"
                elif content is None:
                    error = "missing_model_content"
                else:
                    try:
                        compact = _strict_json_loads(_normalize_model_json(content))
                        plan = materialize_scene_plan(compact, approved_script, script_sha256)
                    except (ValueError, TypeError, SceneValidationError, json.JSONDecodeError) as exc:
                        plan = None
                        error = "invalid_model_decisions"
                        decision_diagnostic = _decision_diagnostic(exc)
    except urllib.error.HTTPError as exc:
        status, error = int(exc.code), "http_error"
        failure_stage = "provider_http_response"
        http_error_category = _http_error_category(status)
        request_id = _safe_request_id(exc.headers)
        retry_after_seconds = _safe_retry_after(exc.headers)
        try:
            provider_error_code = _safe_provider_error_code(
                exc.read(4096 + 1)
            )
        except Exception:
            provider_error_code = None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        error = "network_timeout" if isinstance(reason, TimeoutError) else "network_error"
    except TimeoutError:
        error = "network_timeout"
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        error = "invalid_provider_response"
    except Exception as exc:
        error = "generation_error_" + type(exc).__name__

    report = {
        "diagnostic": "stickman_scene_generation_v2",
        "model": model,
        "served_model": served_model,
        "model_match": served_model == model if served_model is not None else None,
        "exact_model_required": bool(require_exact_model),
        "request_id": request_id,
        "retry_after_seconds": retry_after_seconds,
        "http_error_category": http_error_category,
        "provider_error_code": provider_error_code,
        "request_count": 1,
        "max_completion_tokens": MAX_COMPLETION_TOKENS,
        "timeout_seconds": TIMEOUT_SECONDS,
        "http_status": status,
        "latency_ms": round((time.monotonic() - started) * 1000),
        "finish_reason": finish_reason,
        "usage": usage,
        "plan_valid": plan is not None,
        "error": error,
        "failure_stage": failure_stage if error is not None else None,
        "prompt_characters": len(payload["messages"][1]["content"]),
        "response_characters": len(content) if isinstance(content, str) else None,
        "decision_diagnostic": decision_diagnostic,
    }
    return plan, report


def _read_script(path):
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise SceneValidationError("Approved script could not be read") from exc
    if not raw or len(raw) > MAX_SCRIPT_BYTES:
        raise SceneValidationError("Approved script is empty or exceeds the safety limit")
    script = _strict_json_loads(raw.decode("utf-8"))
    if not isinstance(script, dict):
        raise SceneValidationError("Approved script root must be an object")
    return script, raw


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate compact Stickman visual scenes.")
    parser.add_argument("--script", default="output/script.json")
    parser.add_argument("--output", default="output/stickman/scenes.json")
    parser.add_argument("--model", default=os.environ.get("STICKMAN_MODEL", ""))
    args = parser.parse_args(argv)
    try:
        script, raw = _read_script(args.script)
        digest = hashlib.sha256(raw).hexdigest()
        plan, report = generate_scene_plan(script, digest, model=args.model)
        if plan is None:
            print(json.dumps(report, sort_keys=True))
            return 1
        destination = Path(args.output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        temporary.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(destination)
        print(json.dumps(report, sort_keys=True))
        print("STICKMAN_SCENE_GENERATION_PASS")
        return 0
    except (SceneValidationError, ValueError, UnicodeDecodeError):
        print(json.dumps({
            "diagnostic": "stickman_scene_generation_v2",
            "plan_valid": False,
            "error": "configuration_or_input_error",
        }, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
