"""One-shot, schema-level scene-planning benchmark for the Stickman Engine.

Makes exactly one request per allow-listed model. Uses a fixed synthetic script,
validates generated plans with the production validator, and never writes videos
or stores raw model output.
"""
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from scripts.stickman.model_test import API_URL, CANDIDATE_MODELS, REQUEST_TIMEOUT_SECONDS, MAX_RESPONSE_BYTES
from scripts.stickman.validate import validate_scene_plan, SceneValidationError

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

def evaluate_one(model, api_key):
    if model not in CANDIDATE_MODELS:
        raise ValueError("Model is not approved")
    script_raw = _script_bytes()
    script_hash = hashlib.sha256(script_raw).hexdigest()
    schema = json.loads(Path("scripts/stickman/scene.schema.json").read_text(encoding="utf-8"))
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
        "required_output": {"schema_version": 1, "source_script_sha256": script_hash, "scenes": "exactly seven schema-valid scene objects"}
    }, ensure_ascii=False, separators=(",", ":"))
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0,
        "max_tokens": MAX_TOKENS
    }, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(API_URL, data=body, headers={
        "Authorization": "Bearer " + api_key.strip(),
        "Content-Type": "application/json",
        "Accept": "application/json"
    }, method="POST")
    started = time.monotonic()
    status, error, usage, schema_valid, script_binding_valid = None, None, None, False, False
    metrics = None
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            status = int(response.status)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            error = "response_too_large"
        else:
            envelope = json.loads(raw.decode("utf-8"))
            usage = _usage(envelope) if isinstance(envelope, dict) else None
            content = _extract_content(envelope) if isinstance(envelope, dict) else None
            if content is None:
                error = "missing_model_content"
            else:
                try:
                    plan = json.loads(content)
                    if not isinstance(plan, dict):
                        raise ValueError("not_object")
                    # The production validator checks schema, order, scene count and script hash.
                    validate_scene_plan(plan, SCRIPT, script_hash)
                    schema_valid = True
                    script_binding_valid = plan.get("source_script_sha256") == script_hash
                    metrics = _score(plan)
                except (json.JSONDecodeError, ValueError, SceneValidationError):
                    error = "scene_plan_validation_failed"
    except urllib.error.HTTPError as exc:
        status, error = int(exc.code), "http_error"
    except urllib.error.URLError as exc:
        error = "network_error"
    except TimeoutError:
        error = "network_timeout"
    except (UnicodeDecodeError, json.JSONDecodeError):
        error = "invalid_response_json"
    except Exception as exc:
        error = "benchmark_error_" + type(exc).__name__
    return {
        "model": model, "http_status": status, "accepted": status is not None and 200 <= status < 300,
        "latency_ms": round((time.monotonic() - started) * 1000),
        "schema_valid": schema_valid, "approved_script_binding_valid": script_binding_valid,
        "metrics": metrics, "usage": usage, "error": error
    }

def run_benchmark(api_key=None):
    key = api_key if api_key is not None else os.environ.get("GONKA_API_KEY", "")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("GONKA_API_KEY is missing")
    return {
        "diagnostic": "stickman_scene_planning_benchmark",
        "request_policy": "exactly_one_request_per_model_no_retries",
        "benchmark_script": "fixed_octopus_breathing_7_scene_v1",
        "results": [evaluate_one(model, key) for model in CANDIDATE_MODELS]
    }

def main():
    try:
        report = run_benchmark()
    except ValueError:
        print(json.dumps({"diagnostic": "stickman_scene_planning_benchmark", "completed": False, "error": "configuration_error"}, sort_keys=True))
        return 2
    report["completed"] = True
    print(json.dumps(report, sort_keys=True))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
