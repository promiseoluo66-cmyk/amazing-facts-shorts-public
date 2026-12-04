"""Fail-closed validation for Stickman Engine visual scene plans.

The approved script is read-only input. This module validates the visual plan
against the versioned schema and verifies its exact source-script binding.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from scripts.stickman.schema import SCHEMA_VERSION, load_scene_schema

MAX_SCRIPT_BYTES = 512 * 1024
MAX_SCENE_PLAN_BYTES = 256 * 1024


class SceneValidationError(ValueError):
    """Raised when a scene plan or its approved script binding is unsafe."""


def _reject_constant(value):
    raise SceneValidationError("Non-standard JSON numeric constant is not allowed: " + value)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SceneValidationError("Duplicate JSON object key: " + str(key))
        result[key] = value
    return result


def _load_json_bytes(raw, label):
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except UnicodeDecodeError as exc:
        raise SceneValidationError(label + " must be UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise SceneValidationError(
            "%s is not valid JSON (line %d, column %d)" %
            (label, exc.lineno, exc.colno)
        ) from exc


def _read_limited(path, limit, label):
    path = Path(path)
    try:
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
    except OSError as exc:
        raise SceneValidationError(label + " could not be read") from exc
    if len(raw) > limit:
        raise SceneValidationError(label + " exceeds the %d-byte safety limit" % limit)
    if not raw:
        raise SceneValidationError(label + " is empty")
    return raw


def _script_scene_texts(script):
    if not isinstance(script, dict):
        raise SceneValidationError("Approved script root must be a JSON object")
    narration = script.get("narration")
    scenes = script.get("scenes")
    if not isinstance(narration, str) or not narration.strip():
        raise SceneValidationError("Approved script narration is missing or invalid")
    if not isinstance(scenes, list) or not 7 <= len(scenes) <= 9:
        raise SceneValidationError("Approved script must contain 7 to 9 scenes")

    texts = []
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            raise SceneValidationError("Approved script scene %d must be an object" % index)
        text = scene.get("text")
        visual = scene.get("visual")
        if not isinstance(text, str) or not text.strip():
            raise SceneValidationError("Approved script scene %d has no narration text" % index)
        if not isinstance(visual, str) or not visual.strip():
            raise SceneValidationError("Approved script scene %d has no visual description" % index)
        texts.append(text.strip())

    if " ".join(texts) != narration.strip():
        raise SceneValidationError(
            "Approved script scene text does not exactly match its narration"
        )
    return texts


def validate_scene_plan(plan, approved_script, source_script_sha256):
    """Validate a decoded scene plan against the approved script and its exact file hash.

    Returns a small summary dictionary. Raises SceneValidationError on any failure.
    """
    if not isinstance(plan, dict):
        raise SceneValidationError("Scene plan root must be a JSON object")
    if not isinstance(approved_script, dict):
        raise SceneValidationError("Approved script root must be a JSON object")
    if not isinstance(source_script_sha256, str) or len(source_script_sha256) != 64:
        raise SceneValidationError("Approved script SHA-256 is invalid")

    script_texts = _script_scene_texts(approved_script)
    try:
        schema = load_scene_schema()
        Draft202012Validator.check_schema(schema)
    except Exception as exc:
        raise SceneValidationError("Installed scene schema is invalid: " + type(exc).__name__) from exc

    errors = sorted(
        Draft202012Validator(schema).iter_errors(plan),
        key=lambda error: (tuple(str(part) for part in error.absolute_path), error.message),
    )
    if errors:
        first = errors[0]
        location = "$"
        for part in first.absolute_path:
            location += "[%s]" % part if isinstance(part, int) else "." + str(part)
        safe_messages = {
            "additionalProperties": "contains an unapproved field",
            "enum": "contains a value outside the allowed choices",
            "maxItems": "contains too many items",
            "minItems": "contains too few items",
            "maximum": "contains a number above the allowed limit",
            "minimum": "contains a number below the allowed limit",
            "pattern": "does not match the required pattern",
            "required": "is missing a required field",
            "type": "has an invalid data type",
        }
        detail = "%s: %s" % (
            location,
            safe_messages.get(first.validator, "violates the %s rule" % first.validator),
        )
        if len(errors) > 1:
            detail += " (and %d more schema error(s))" % (len(errors) - 1)
        raise SceneValidationError("Scene plan failed schema validation: " + detail)

    if plan["schema_version"] != SCHEMA_VERSION:
        raise SceneValidationError("Scene plan schema version is unsupported")
    if plan["source_script_sha256"] != source_script_sha256:
        raise SceneValidationError("Scene plan was generated for a different approved script")

    visual_scenes = plan["scenes"]
    if len(visual_scenes) != len(script_texts):
        raise SceneValidationError(
            "Scene plan has %d scenes but the approved script has %d" %
            (len(visual_scenes), len(script_texts))
        )

    expected_indices = list(range(len(script_texts)))
    actual_indices = [scene["script_scene_index"] for scene in visual_scenes]
    if actual_indices != expected_indices:
        raise SceneValidationError(
            "script_scene_index values must cover every approved scene exactly once in order"
        )

    return {
        "verdict": "pass",
        "schema_version": SCHEMA_VERSION,
        "scene_count": len(visual_scenes),
        "source_script_sha256": source_script_sha256,
    }


def validate_scene_files(scene_plan_path, approved_script_path):
    """Read bounded files, compute the exact script hash, and validate the plan."""
    script_bytes = _read_limited(approved_script_path, MAX_SCRIPT_BYTES, "Approved script")
    plan_bytes = _read_limited(scene_plan_path, MAX_SCENE_PLAN_BYTES, "Scene plan")
    script = _load_json_bytes(script_bytes, "Approved script")
    plan = _load_json_bytes(plan_bytes, "Scene plan")
    script_hash = hashlib.sha256(script_bytes).hexdigest()
    return validate_scene_plan(plan, script, script_hash)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Validate a Stickman visual scene plan against the approved script."
    )
    parser.add_argument("--scene-plan", default="output/stickman/scenes.json")
    parser.add_argument("--script", default="output/script.json")
    args = parser.parse_args(argv)

    try:
        result = validate_scene_files(args.scene_plan, args.script)
    except SceneValidationError as exc:
        print("STICKMAN_SCENE_VALIDATION_FAILED: " + str(exc), file=sys.stderr)
        return 1

    print(json.dumps(result, sort_keys=True))
    print("STICKMAN_SCENE_VALIDATION_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
