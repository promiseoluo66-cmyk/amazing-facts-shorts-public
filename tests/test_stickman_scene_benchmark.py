"""Offline tests for the real-schema scene-planning benchmark."""
import json
import unittest
from unittest.mock import patch
from scripts.stickman import scene_benchmark as bench

class Response:
    status = 200
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, size=-1):
        # A schema-valid minimal plan for every approved script scene.
        import hashlib
        raw = bench._script_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        plan = {"schema_version": 1, "source_script_sha256": digest, "scenes": []}
        for i in range(7):
            plan["scenes"].append({
                "script_scene_index": i, "background": "ocean", "layout": "center",
                "camera": "static", "motion": "none", "characters": [],
                "props": [{"kind": "octopus", "x": 0.5, "y": 0.5, "scale": 1}],
                "connectors": []
            })
        envelope = {"choices":[{"message":{"content":json.dumps(plan)}}],
                    "usage":{"prompt_tokens":100,"completion_tokens":200,"total_tokens":300}}
        return json.dumps(envelope).encode()

class SceneBenchmarkTests(unittest.TestCase):
    def test_fixed_script_has_seven_scenes_and_exact_narration(self):
        self.assertEqual(len(bench.SCRIPT["scenes"]), 7)
        self.assertEqual(" ".join(s["text"] for s in bench.SCRIPT["scenes"]), bench.SCRIPT["narration"])
    def test_schema_valid_plan_is_scored(self):
        with patch("scripts.stickman.scene_benchmark.urllib.request.urlopen", return_value=Response()) as call:
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertTrue(result["schema_valid"])
        self.assertTrue(result["approved_script_binding_valid"])
        self.assertEqual(result["metrics"]["scene_count"], 7)
        self.assertEqual(call.call_count, 1)
    def test_all_approved_models_called_exactly_once(self):
        with patch("scripts.stickman.scene_benchmark.evaluate_one", side_effect=[{"model":m} for m in bench.CANDIDATE_MODELS]) as call:
            result = bench.run_benchmark("key")
        self.assertEqual(call.call_count, len(bench.CANDIDATE_MODELS))
        self.assertEqual(len(result["results"]), len(bench.CANDIDATE_MODELS))
        self.assertEqual(result["request_policy"], "exactly_one_request_per_model_no_retries")
    def test_missing_key_stops_before_any_requests(self):
        with patch.dict("os.environ", {"GONKA_API_KEY": ""}), patch("scripts.stickman.scene_benchmark.evaluate_one") as call:
            with self.assertRaises(ValueError): bench.run_benchmark()
            call.assert_not_called()
    def test_model_output_failing_schema_is_not_scored(self):
        class Bad(Response):
            def read(self, size=-1):
                return json.dumps({"choices":[{"message":{"content":"{}"}}]}).encode()
        with patch("scripts.stickman.scene_benchmark.urllib.request.urlopen", return_value=Bad()):
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertFalse(result["schema_valid"])
        self.assertIsNone(result["metrics"])
        self.assertEqual(result["error"], "scene_plan_validation_failed")

if __name__ == "__main__": unittest.main()
