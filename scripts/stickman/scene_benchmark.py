"""One-shot benchmark that exercises the production Stickman Engine V2 path.

Each approved model receives exactly one sequential request through
scene_generate.generate_scene_plan. That production module validates compact
model decisions and materializes the existing scene contract in Python.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path

from scripts.stickman.model_test import CANDIDATE_MODELS
from scripts.stickman.scene_generate import (
    MAX_COMPLETION_TOKENS,
    TIMEOUT_SECONDS,
    generate_scene_plan,
)

__test__ = False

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
        {"text": "The third heart sends blood to the rest of the body.", "visual": "One heart connects to the body."},
    ],
}


def _script_bytes():
    """Use deterministic bytes so the plan is bound to this benchmark script."""
    return json.dumps(
        SCRIPT, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def _score(plan):
    """Score only a plan already accepted by the production validator."""
    scenes = plan["scenes"]
    props = sum(len(scene["props"]) for scene in scenes)
    connectors = sum(len(scene["connectors"]) for scene in scenes)
    characters = sum(len(scene["characters"]) for scene in scenes)
    diversity = len({
        (scene["background"], scene["layout"], scene["camera"], scene["motion"])
        for scene in scenes
    })
    return {
        "scene_count": len(scenes),
        "all_scenes_have_visual_elements": all(
            scene["characters"] or scene["props"] or scene["connectors"]
            for scene in scenes
        ),
        "distinct_scene_designs": diversity,
        "total_characters": characters,
        "total_props": props,
        "total_connectors": connectors,
        "visual_richness_score": min(100, round(
            25 * sum(bool(scene["characters"]) for scene in scenes) / len(scenes)
            + 35 * sum(bool(scene["props"]) for scene in scenes) / len(scenes)
            + 20 * sum(bool(scene["connectors"]) for scene in scenes) / len(scenes)
            + 20 * diversity / len(scenes)
        )),
    }


_FAILURE_PHASES = {
    "opening_connection_or_waiting_for_headers": "response_headers",
    "reading_response_body": "response_body",
    "parsing_provider_response": "response_validation",
    "provider_http_response": "http_response",
}


def _safe_usage(value):
    if not isinstance(value, dict):
        return None
    usage = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        number = value.get(key)
        if isinstance(number, int) and not isinstance(number, bool) and number >= 0:
            usage[key] = number
    return usage or None


def _safe_optional_int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _safe_finish_reason(value):
    if not isinstance(value, str):
        return None
    import re
    return value[:40] if re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", value) else None


def _safe_request_id(value):
    if not isinstance(value, str) or len(value) > 128:
        return None
    import re
    return value if re.fullmatch(r"[A-Za-z0-9._:-]+", value) else None


def _safe_retry_after(value):
    seconds = _safe_optional_int(value)
    return seconds if seconds is not None and seconds <= 86400 else None


def evaluate_one(model, api_key, approved_script=None, script_sha256=None):
    """Run the production V2 generator once and return an allow-listed report."""
    if model not in CANDIDATE_MODELS:
        raise ValueError("Model is not approved")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("WEKOYA_API_KEY is missing")

    script = approved_script if approved_script is not None else SCRIPT
    digest = script_sha256 or hashlib.sha256(_script_bytes()).hexdigest()
    plan, generation = generate_scene_plan(
        script, digest, api_key=api_key, model=model, require_exact_model=True
    )
    generation = generation if isinstance(generation, dict) else {}

    status = generation.get("http_status")
    accepted = (
        isinstance(status, int)
        and not isinstance(status, bool)
        and 200 <= status < 300
    )
    schema_valid = plan is not None and generation.get("plan_valid") is True
    script_binding_valid = (
        isinstance(plan, dict)
        and plan.get("source_script_sha256") == digest
    )
    served_model = generation.get("served_model")
    model_match = (
        served_model == model if isinstance(served_model, str) else None
    )
    # A successful response must attest the exact requested model. A rejected
    # HTTP request has no served model and must retain its real HTTP diagnosis.
    if accepted and model_match is not True:
        plan = None
        schema_valid = False
        script_binding_valid = False
    metrics = _score(plan) if schema_valid and script_binding_valid else None
    raw_error = generation.get("error")
    error = raw_error if isinstance(raw_error, str) and len(raw_error) <= 64 else (
        None if plan is not None else "generation_failed"
    )
    if accepted and model_match is not True:
        error = "unexpected_served_model"
    failure_stage = generation.get("failure_stage")
    failure_phase = _FAILURE_PHASES.get(failure_stage, "generation") if error else None
    request_count = generation.get("request_count")

    passed = (
        type(request_count) is int
        and request_count == 1
        and accepted
        and schema_valid
        and script_binding_valid
        and metrics is not None
        and error is None
    )
    return {
        "model": model,
        "served_model": served_model if isinstance(served_model, str) else None,
        "model_match": model_match,
        "http_status": status if isinstance(status, int) and not isinstance(status, bool) else None,
        "accepted": accepted,
        "passed": passed,
        "latency_ms": _safe_optional_int(generation.get("latency_ms")),
        "failure_phase": failure_phase,
        "schema_valid": schema_valid,
        "approved_script_binding_valid": script_binding_valid,
        "metrics": metrics,
        "usage": _safe_usage(generation.get("usage")),
        "error": error,
        "http_error_category": (
            generation.get("http_error_category")
            if generation.get("http_error_category") in {
                "authentication_or_access", "account_or_billing_state",
                "rate_or_capacity_limit", "provider_or_upstream", "http_error"
            } else None
        ),
        "provider_error_code": _safe_finish_reason(
            generation.get("provider_error_code")
        ),
        "failure_stage": failure_stage if failure_stage in _FAILURE_PHASES else (
            "unknown" if error else None
        ),
        "finish_reason": _safe_finish_reason(generation.get("finish_reason")),
        "request_id": _safe_request_id(generation.get("request_id")),
        "retry_after_seconds": _safe_retry_after(
            generation.get("retry_after_seconds")
        ),
        "request_count": request_count if type(request_count) is int and request_count == 1 else None,
        "max_completion_tokens": _safe_optional_int(
            generation.get("max_completion_tokens")
        ),
        "timeout_seconds": _safe_optional_int(generation.get("timeout_seconds")),
        "prompt_characters": _safe_optional_int(generation.get("prompt_characters")),
        "response_characters": _safe_optional_int(generation.get("response_characters")),
    }


def run_benchmark(api_key=None, models=None):
    """Run exactly one sequential V2 request for each explicitly selected model."""
    key = api_key if api_key is not None else os.environ.get("WEKOYA_API_KEY", "")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("WEKOYA_API_KEY is missing")
    selected_models = list(CANDIDATE_MODELS if models is None else models)
    if (
        not selected_models
        or len(selected_models) != len(set(selected_models))
        or any(model not in CANDIDATE_MODELS for model in selected_models)
    ):
        raise ValueError("Requested model selection is not approved")
    script_raw = _script_bytes()
    script_hash = hashlib.sha256(script_raw).hexdigest()
    # Deliberately sequential: no fan-out, retries, or hidden extra requests.
    results = [
        evaluate_one(model, key, SCRIPT, script_hash)
        for model in selected_models
    ]
    return {
        "diagnostic": "stickman_scene_planning_benchmark",
        "benchmark_contract": "stickman_scene_generation_v2",
        "request_policy": "one_v2_request_per_selected_model_no_retries",
        "benchmark_script": "fixed_octopus_breathing_7_scene_v2",
        "production_generator": {
            "max_completion_tokens": MAX_COMPLETION_TOKENS,
            "timeout_seconds": TIMEOUT_SECONDS,
        },
        "expected_models": selected_models,
        "results": results,
    }


def _all_candidates_passed(report):
    """Require one successful, validated result for every selected model in order."""
    expected = report.get("expected_models")
    results = report.get("results")
    if (
        not isinstance(expected, list)
        or not expected
        or any(model not in CANDIDATE_MODELS for model in expected)
        or not isinstance(results, list)
        or len(results) != len(expected)
    ):
        return False
    if [
        item.get("model") if isinstance(item, dict) else None
        for item in results
    ] != expected:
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
    parser = argparse.ArgumentParser(
        description="Run the Stickman V2 scene-planning benchmark."
    )
    parser.add_argument(
        "--report-path",
        default="benchmark-report.json",
        help="Path for the sanitized JSON report (default: benchmark-report.json).",
    )
    parser.add_argument(
        "--model",
        choices=CANDIDATE_MODELS,
        help="Run exactly one approved model instead of the full comparison.",
    )
    args = parser.parse_args(argv)

    try:
        selected_models = [args.model] if args.model else None
        report = run_benchmark(models=selected_models)
        report["completed"] = True
        report["all_candidates_passed"] = _all_candidates_passed(report)
    except ValueError:
        report = {
            "diagnostic": "stickman_scene_planning_benchmark",
            "benchmark_contract": "stickman_scene_generation_v2",
            "request_policy": "one_v2_request_per_selected_model_no_retries",
            "expected_models": [args.model] if args.model else list(CANDIDATE_MODELS),
            "results": [],
            "completed": False,
            "all_candidates_passed": False,
            "error": "configuration_error",
        }

    _write_report(args.report_path, report)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["completed"] and report["all_candidates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
