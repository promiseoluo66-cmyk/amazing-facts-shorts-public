"""Runtime and cross-file safety tests for Stickman scene validation."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.stickman.validate import (
    MAX_SCENE_PLAN_BYTES,
    SceneValidationError,
    validate_scene_files,
    validate_scene_plan,
)


def approved_script():
    scenes = [
        {"text": "Fact sentence %d." % index, "visual": "test visual %d" % index}
        for index in range(7)
    ]
    return {
        "title": "Test title",
        "narration": " ".join(scene["text"] for scene in scenes),
        "scenes": scenes,
    }


def valid_plan(script, script_hash):
    return {
        "schema_version": 1,
        "source_script_sha256": script_hash,
        "scenes": [
            {
                "script_scene_index": index,
                "background": "paper",
                "layout": "center",
                "camera": "static",
                "motion": "none",
                "characters": [
                    {
                        "pose": "explaining",
                        "expression": "curious",
                        "x": 0.5,
                        "y": 0.65,
                        "scale": 1.0,
                        "facing": "right",
                    }
                ],
                "props": [],
                "connectors": [],
            }
            for index, _ in enumerate(script["scenes"])
        ],
    }


class StickmanRuntimeValidationTests(unittest.TestCase):
    def setUp(self):
        self.script = approved_script()
        self.script_bytes = (json.dumps(self.script, ensure_ascii=False) + "\n").encode("utf-8")
        self.script_hash = hashlib.sha256(self.script_bytes).hexdigest()
        self.plan = valid_plan(self.script, self.script_hash)

    def test_valid_scene_plan_is_accepted_and_returns_summary(self):
        result = validate_scene_plan(self.plan, self.script, self.script_hash)
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(result["scene_count"], 7)
        self.assertEqual(result["source_script_sha256"], self.script_hash)

    def test_plan_for_different_script_is_rejected(self):
        with self.assertRaisesRegex(SceneValidationError, "different approved script"):
            validate_scene_plan(self.plan, self.script, "b" * 64)

    def test_duplicate_missing_or_out_of_order_script_indices_are_rejected(self):
        for indices in ([0, 1, 2, 3, 4, 5, 5], [1, 0, 2, 3, 4, 5, 6], [0, 1, 2, 3, 4, 5, 8]):
            with self.subTest(indices=indices):
                broken = json.loads(json.dumps(self.plan))
                for scene, index in zip(broken["scenes"], indices):
                    scene["script_scene_index"] = index
                with self.assertRaisesRegex(SceneValidationError, "exactly once in order"):
                    validate_scene_plan(broken, self.script, self.script_hash)

    def test_scene_count_must_match_approved_script(self):
        broken = json.loads(json.dumps(self.plan))
        broken["scenes"].append(dict(broken["scenes"][-1]))
        with self.assertRaisesRegex(SceneValidationError, "has 8 scenes"):
            validate_scene_plan(broken, self.script, self.script_hash)

    def test_approved_script_scene_text_must_match_narration_exactly(self):
        broken = json.loads(json.dumps(self.script))
        broken["scenes"][0]["text"] = "Changed after approval."
        with self.assertRaisesRegex(SceneValidationError, "does not exactly match"):
            validate_scene_plan(self.plan, broken, self.script_hash)

    def test_schema_rejects_free_form_caption_and_unknown_visual_action(self):
        broken = json.loads(json.dumps(self.plan))
        broken["scenes"][0]["caption"] = "Invented claim"
        with self.assertRaisesRegex(SceneValidationError, "schema validation"):
            validate_scene_plan(broken, self.script, self.script_hash)

    def test_malformed_approved_script_is_rejected(self):
        for malformed in (None, [], {"narration": "text", "scenes": []}):
            with self.subTest(malformed=malformed):
                with self.assertRaises(SceneValidationError):
                    validate_scene_plan(self.plan, malformed, self.script_hash)

    def test_file_validator_checks_exact_script_bytes_and_valid_json(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script_path = root / "script.json"
            plan_path = root / "scenes.json"
            script_path.write_bytes(self.script_bytes)
            plan_path.write_text(json.dumps(self.plan), encoding="utf-8")
            result = validate_scene_files(plan_path, script_path)
            self.assertEqual(result["verdict"], "pass")

            plan_path.write_text("{not-json", encoding="utf-8")
            with self.assertRaisesRegex(SceneValidationError, "not valid JSON"):
                validate_scene_files(plan_path, script_path)

    def test_duplicate_json_keys_and_nonstandard_numbers_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script_path = root / "script.json"
            plan_path = root / "scenes.json"
            script_path.write_bytes(self.script_bytes)
            plan_path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
            with self.assertRaisesRegex(SceneValidationError, "Duplicate JSON object key"):
                validate_scene_files(plan_path, script_path)

            plan_path.write_text('{"value":NaN}', encoding="utf-8")
            with self.assertRaisesRegex(SceneValidationError, "Non-standard JSON"):
                validate_scene_files(plan_path, script_path)

    def test_scene_plan_file_size_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script_path = root / "script.json"
            plan_path = root / "scenes.json"
            script_path.write_bytes(self.script_bytes)
            plan_path.write_bytes(b" " * (MAX_SCENE_PLAN_BYTES + 1))
            with self.assertRaisesRegex(SceneValidationError, "safety limit"):
                validate_scene_files(plan_path, script_path)


if __name__ == "__main__":
    unittest.main()
