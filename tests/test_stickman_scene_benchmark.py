"""Offline tests for the production Stickman V2 benchmark contract."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from scripts.stickman import scene_benchmark as bench
from scripts.stickman import scene_generate


def _script():
    texts = [
        "An octopus lives underwater.",
        "Water flows over its gills.",
        "The gills take oxygen from the water.",
        "Blood carries oxygen around its body.",
        "An octopus has three hearts.",
        "Two hearts pump blood to the gills.",
        "The third heart sends blood to the rest of the body.",
    ]
    visuals = [
        "An octopus in the ocean.",
        "Water moves past the gills.",
        "Oxygen enters the gills.",
        "Blood carries oxygen through the body.",
        "Show three hearts.",
        "Two hearts connect to gills.",
        "One heart connects to the body.",
    ]
    return {
        "title": "How an octopus breathes underwater",
        "narration": " ".join(texts),
        "scenes": [
            {"text": text, "visual": visual}
            for text, visual in zip(texts, visuals)
        ],
    }


def _valid_plan(script, digest):
    decisions = {
        "scenes": [
            {
                "i": index,
                "bg": "ocean",
                "l": "center",
                "c": "static",
                "m": "none",
                "a": True,
                "pose": "swimming",
                "face": "curious",
                "p": ["octopus"],
                "x": [],
            }
            for index in range(len(script["scenes"]))
        ]
    }
    return scene_generate.materialize_scene_plan(decisions, script, digest)


def _generation_report(model, plan, **overrides):
    report = {
        "diagnostic": "stickman_scene_generation_v2",
        "model": model,
        "served_model": model,
        "model_match": True,
        "exact_model_required": True,
        "request_count": 1,
        "max_completion_tokens": 1200,
        "timeout_seconds": 60,
        "http_status": 200 if plan is not None else None,
        "latency_ms": 3210,
        "finish_reason": "stop" if plan is not None else None,
        "usage": {
            "prompt_tokens": 400,
            "completion_tokens": 300,
            "total_tokens": 700,
        },
        "plan_valid": plan is not None,
        "error": None if plan is not None else "invalid_model_decisions",
        "failure_stage": None if plan is not None else "parsing_provider_response",
        "prompt_characters": 1200,
        "response_characters": 900,
    }
    report.update(overrides)
    return report


class SceneBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.script = _script()
        self.script_bytes = bench._script_bytes()
        self.digest = hashlib.sha256(self.script_bytes).hexdigest()
        self.plan = _valid_plan(self.script, self.digest)

    def test_benchmark_script_has_seven_scenes_and_exact_narration(self):
        self.assertEqual(len(bench.SCRIPT["scenes"]), 7)
        self.assertEqual(
            " ".join(scene["text"] for scene in bench.SCRIPT["scenes"]),
            bench.SCRIPT["narration"],
        )

    def test_benchmark_payload_uses_compact_production_v2_contract(self):
        payload = scene_generate.build_request_payload(
            self.script, bench.CANDIDATE_MODELS[0]
        )
        user_payload = json.loads(payload["messages"][1]["content"])
        self.assertIn("decision_schema", user_payload)
        self.assertEqual(len(user_payload["scenes"]), 7)
        self.assertEqual(payload["max_tokens"], scene_generate.MAX_COMPLETION_TOKENS)
        self.assertEqual(payload["max_tokens"], 1200)
        self.assertNotIn("schema", user_payload)
        self.assertLessEqual(
            len(payload["messages"][1]["content"].encode("utf-8")),
            scene_generate.MAX_USER_PROMPT_BYTES,
        )

    def test_each_candidate_uses_production_generator_once_in_order(self):
        calls = []

        def generate(script, digest, api_key=None, model=None, require_exact_model=False):
            calls.append((model, digest, api_key, require_exact_model))
            return self.plan, _generation_report(model, self.plan)

        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            side_effect=generate,
        ) as generator:
            report = bench.run_benchmark(api_key="test-secret")

        self.assertEqual(generator.call_count, len(bench.CANDIDATE_MODELS))
        self.assertEqual(
            [entry[0] for entry in calls], list(bench.CANDIDATE_MODELS)
        )
        self.assertTrue(all(entry[1] == self.digest for entry in calls))
        self.assertTrue(all(entry[2] == "test-secret" for entry in calls))
        self.assertTrue(all(entry[3] is True for entry in calls))
        self.assertEqual(report["request_policy"], "one_v2_request_per_selected_model_no_retries")
        self.assertEqual(report["benchmark_contract"], "stickman_scene_generation_v2")
        self.assertEqual(report["results"][0]["metrics"]["scene_count"], 7)
        self.assertTrue(all(item["passed"] for item in report["results"]))

    def test_selected_model_runs_exactly_one_production_request(self):
        calls = []

        def generate(script, digest, api_key=None, model=None, require_exact_model=False):
            calls.append(model)
            return self.plan, _generation_report(model, self.plan)

        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            side_effect=generate,
        ) as generator:
            report = bench.run_benchmark(
                api_key="test-secret",
                models=["deepseek-v4.1-flash"],
            )

        self.assertEqual(generator.call_count, 1)
        self.assertEqual(calls, ["deepseek-v4.1-flash"])
        self.assertEqual(report["expected_models"], ["deepseek-v4.1-flash"])
        self.assertEqual(len(report["results"]), 1)
        self.assertTrue(bench._all_candidates_passed(report))

    def test_selected_model_rejects_unapproved_or_duplicate_models(self):
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan"
        ) as generator:
            with self.assertRaises(ValueError):
                bench.run_benchmark(
                    api_key="test-secret",
                    models=["not-approved"],
                )
            with self.assertRaises(ValueError):
                bench.run_benchmark(
                    api_key="test-secret",
                    models=["deepseek-v4.1-flash", "deepseek-v4.1-flash"],
                )
            generator.assert_not_called()

    def test_generation_report_is_allowlisted_and_does_not_leak_raw_output(self):
        unsafe_report = _generation_report(
            bench.CANDIDATE_MODELS[0],
            self.plan,
            raw_model_output="private prompt injection",
            api_key="test-secret",
            request_id="req-safe_123",
            retry_after_seconds=45,
        )
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            return_value=(self.plan, unsafe_report),
        ):
            result = bench.evaluate_one(
                bench.CANDIDATE_MODELS[0], "test-secret"
            )
        encoded = json.dumps(result)
        self.assertNotIn("private prompt injection", encoded)
        self.assertNotIn("test-secret", encoded)
        self.assertNotIn("raw_model_output", result)
        self.assertNotIn("api_key", result)
        self.assertEqual(result["request_id"], "req-safe_123")
        self.assertEqual(result["retry_after_seconds"], 45)

    def test_benchmark_rejects_a_silent_provider_model_substitution(self):
        report = _generation_report(
            bench.CANDIDATE_MODELS[0],
            self.plan,
            served_model="some-other/model",
            model_match=False,
        )
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            return_value=(self.plan, report),
        ):
            result = bench.evaluate_one(
                bench.CANDIDATE_MODELS[0], "test-secret"
            )
        self.assertFalse(result["passed"])
        self.assertEqual(result["served_model"], "some-other/model")
        self.assertFalse(result["model_match"])
        self.assertEqual(result["error"], "unexpected_served_model")

    def test_benchmark_fails_closed_if_exact_model_attestation_is_missing(self):
        report = _generation_report(
            bench.CANDIDATE_MODELS[0],
            self.plan,
            served_model="some-other/model",
            model_match=False,
            exact_model_required=False,
        )
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            return_value=(self.plan, report),
        ):
            result = bench.evaluate_one(
                bench.CANDIDATE_MODELS[0], "test-secret"
            )
        self.assertFalse(result["passed"])
        self.assertEqual(result["error"], "unexpected_served_model")

    def test_boolean_request_count_does_not_satisfy_one_request_contract(self):
        report = _generation_report(
            bench.CANDIDATE_MODELS[0], self.plan, request_count=True
        )
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            return_value=(self.plan, report),
        ):
            result = bench.evaluate_one(
                bench.CANDIDATE_MODELS[0], "test-secret"
            )
        self.assertFalse(result["passed"])

    def test_http_403_is_not_misreported_as_model_substitution(self):
        report = _generation_report(
            bench.CANDIDATE_MODELS[0],
            None,
            http_status=403,
            error="http_error",
            failure_stage="provider_http_response",
            served_model=None,
            model_match=None,
            http_error_category="authentication_or_access",
            provider_error_code="account_access_denied",
        )
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            return_value=(None, report),
        ):
            result = bench.evaluate_one(
                bench.CANDIDATE_MODELS[0], "test-secret"
            )
        self.assertFalse(result["passed"])
        self.assertEqual(result["error"], "http_error")
        self.assertEqual(result["http_status"], 403)
        self.assertIsNone(result["model_match"])
        self.assertEqual(result["failure_phase"], "http_response")
        self.assertEqual(
            result["http_error_category"], "authentication_or_access"
        )
        self.assertEqual(result["provider_error_code"], "account_access_denied")

    def test_invalid_production_decisions_are_not_scored(self):
        report = _generation_report(
            bench.CANDIDATE_MODELS[0],
            None,
            http_status=200,
            error="invalid_model_decisions",
            failure_stage="parsing_provider_response",
        )
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            return_value=(None, report),
        ):
            result = bench.evaluate_one(
                bench.CANDIDATE_MODELS[0], "test-secret"
            )
        self.assertFalse(result["passed"])
        self.assertFalse(result["schema_valid"])
        self.assertIsNone(result["metrics"])
        self.assertEqual(result["error"], "invalid_model_decisions")
        self.assertEqual(result["failure_phase"], "response_validation")

    def test_header_timeout_is_reported_as_production_generator_timeout(self):
        report = _generation_report(
            bench.CANDIDATE_MODELS[0],
            None,
            http_status=None,
            error="network_timeout",
            failure_stage="opening_connection_or_waiting_for_headers",
        )
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            return_value=(None, report),
        ):
            result = bench.evaluate_one(
                bench.CANDIDATE_MODELS[0], "test-secret"
            )
        self.assertEqual(result["error"], "network_timeout")
        self.assertEqual(result["failure_phase"], "response_headers")
        self.assertIsNone(result["http_status"])

    def test_body_timeout_is_distinguished_from_header_timeout(self):
        report = _generation_report(
            bench.CANDIDATE_MODELS[0],
            None,
            http_status=200,
            error="network_timeout",
            failure_stage="reading_response_body",
        )
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan",
            return_value=(None, report),
        ):
            result = bench.evaluate_one(
                bench.CANDIDATE_MODELS[0], "test-secret"
            )
        self.assertEqual(result["failure_phase"], "response_body")

    def test_missing_key_stops_before_any_model_requests(self):
        with patch.dict("os.environ", {"WEKOYA_API_KEY": ""}), patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan"
        ) as generator:
            with self.assertRaises(ValueError):
                bench.run_benchmark()
            generator.assert_not_called()

    def test_unapproved_model_is_rejected_before_generator_call(self):
        with patch(
            "scripts.stickman.scene_benchmark.generate_scene_plan"
        ) as generator:
            with self.assertRaises(ValueError):
                bench.evaluate_one("unapproved/model", "test-secret")
            generator.assert_not_called()

    def test_cli_returns_nonzero_and_saves_report_when_a_candidate_fails(self):
        results = [
            {
                "model": bench.CANDIDATE_MODELS[0],
                "accepted": True,
                "passed": True,
                "schema_valid": True,
                "approved_script_binding_valid": True,
            },
            {
                "model": bench.CANDIDATE_MODELS[1],
                "accepted": True,
                "passed": False,
                "schema_valid": False,
                "approved_script_binding_valid": False,
                "error": "invalid_model_decisions",
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "report.json")
            with patch(
                "scripts.stickman.scene_benchmark.run_benchmark",
                return_value={
                    "diagnostic": "stickman_scene_planning_benchmark",
                    "expected_models": list(bench.CANDIDATE_MODELS),
                    "results": results,
                },
            ), patch("builtins.print"):
                code = bench.main(["--report-path", path])
            saved = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(code, 1)
        self.assertTrue(saved["completed"])
        self.assertFalse(saved["all_candidates_passed"])

    def test_cli_returns_zero_only_when_every_candidate_passes(self):
        results = [
            {
                "model": model,
                "accepted": True,
                "passed": True,
                "schema_valid": True,
                "approved_script_binding_valid": True,
            }
            for model in bench.CANDIDATE_MODELS
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "report.json")
            with patch(
                "scripts.stickman.scene_benchmark.run_benchmark",
                return_value={
                    "diagnostic": "stickman_scene_planning_benchmark",
                    "expected_models": list(bench.CANDIDATE_MODELS),
                    "results": results,
                },
            ), patch("builtins.print"):
                code = bench.main(["--report-path", path])
            saved = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertTrue(saved["all_candidates_passed"])


if __name__ == "__main__":
    unittest.main()
