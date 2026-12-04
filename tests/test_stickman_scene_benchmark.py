"""Offline tests for the real-schema scene-planning benchmark."""
import io
import json
import socket
import tempfile
import unittest
import urllib.error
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
        request = call.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "AmazingFactsStickmanEngine/1.0")
        self.assertNotEqual(request.get_header("User-agent"), "Python-urllib")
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

    def test_wrapped_socket_timeout_is_classified_as_timeout(self):
        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            side_effect=urllib.error.URLError(socket.timeout("private timeout detail")),
        ):
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertEqual(result["error"], "response_headers_timeout")
        self.assertEqual(result["failure_phase"], "response_headers")
        self.assertNotIn("private timeout detail", json.dumps(result))

    def test_response_body_timeout_is_distinguished_from_header_timeout(self):
        class SlowBody(Response):
            def read(self, size=-1):
                raise socket.timeout("private body timeout detail")

        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            return_value=SlowBody(),
        ) as call:
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertEqual(call.call_count, 1)
        self.assertEqual(result["error"], "response_body_timeout")
        self.assertEqual(result["failure_phase"], "response_body")
        self.assertIsNotNone(result["response_headers_ms"])
        self.assertIsNotNone(result["response_body_ms"])
        self.assertNotIn("private body timeout detail", json.dumps(result))

    def test_direct_header_timeout_is_reported_without_claiming_connect_phase(self):
        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            side_effect=socket.timeout("private header timeout detail"),
        ) as call:
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertEqual(call.call_count, 1)
        self.assertEqual(result["error"], "response_headers_timeout")
        self.assertEqual(result["failure_phase"], "response_headers")
        self.assertIsNone(result["response_body_ms"])
        self.assertNotIn("private header timeout detail", json.dumps(result))

    def test_http_statuses_get_safe_conservative_classifications(self):
        expected = {
            400: "request_rejected",
            401: "authentication_failed",
            403: "permission_denied",
            404: "endpoint_or_model_not_found",
            408: "provider_request_timeout",
            422: "request_rejected",
            429: "rate_limited_or_quota_exceeded",
            503: "provider_server_error",
        }
        for status, label in expected.items():
            with self.subTest(status=status):
                error = urllib.error.HTTPError(
                    bench.API_URL, status, "private provider detail", {},
                    io.BytesIO(b"private provider response body"),
                )
                with patch(
                    "scripts.stickman.scene_benchmark.urllib.request.urlopen",
                    side_effect=error,
                ) as call:
                    result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
                self.assertEqual(call.call_count, 1)
                self.assertEqual(result["http_status"], status)
                self.assertEqual(result["error"], label)
                self.assertEqual(result["failure_phase"], "response_headers")
                self.assertNotIn("private provider", json.dumps(result))

    def test_http_error_captures_request_id_and_safe_provider_fields(self):
        body = json.dumps({
            "error": {
                "code": "invalid_api_key",
                "type": "authentication_error",
                "message": "Key secret-key was rejected",
            }
        }).encode("utf-8")
        error = urllib.error.HTTPError(
            bench.API_URL, 403, "Forbidden",
            {"X-Request-Id": "req_abc-123"}, io.BytesIO(body),
        )
        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            side_effect=error,
        ):
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret-key")
        self.assertEqual(result["request_id"], "req_abc-123")
        self.assertEqual(result["provider_error_code"], "invalid_api_key")
        self.assertEqual(result["provider_error_type"], "authentication_error")
        self.assertIn("[REDACTED]", result["provider_error_message"])
        self.assertNotIn("secret-key", json.dumps(result))

    def test_http_error_supports_gateway_headers_and_top_level_json(self):
        body = json.dumps({
            "message": "Gateway rejected request",
            "detail": "model access is not enabled",
            "code": "model_access_denied",
        }).encode("utf-8")
        error = urllib.error.HTTPError(
            bench.API_URL, 403, "Forbidden",
            {"CF-Ray": "ray-123abc", "Content-Type": "application/json", "Server": "gateway"},
            io.BytesIO(body),
        )
        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            side_effect=error,
        ):
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertEqual(result["request_id"], "ray-123abc")
        self.assertEqual(result["provider_error_format"], "json_top_level")
        self.assertEqual(result["provider_error_code"], "model_access_denied")
        self.assertEqual(result["provider_error_message"], "Gateway rejected request")
        self.assertEqual(result["provider_content_type"], "application/json")
        self.assertEqual(result["provider_server"], "gateway")

    def test_http_error_records_only_format_for_non_json_or_empty_body(self):
        for body, expected in ((b"<html>private gateway page</html>", "non_json"), (b"", "empty")):
            error = urllib.error.HTTPError(
                bench.API_URL, 403, "Forbidden", {"Request-Id": "req-456"}, io.BytesIO(body)
            )
            with self.subTest(expected=expected), patch(
                "scripts.stickman.scene_benchmark.urllib.request.urlopen",
                side_effect=error,
            ):
                result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
            self.assertEqual(result["provider_error_format"], expected)
            self.assertNotIn("private gateway page", json.dumps(result))

    def test_http_error_does_not_expose_unstructured_or_oversized_body(self):
        body = b'{"message":"raw private detail"}'
        error = urllib.error.HTTPError(
            bench.API_URL, 403, "Forbidden",
            {"X-Request-Id": "bad id with spaces"}, io.BytesIO(body),
        )
        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            side_effect=error,
        ):
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertIsNone(result["request_id"])
        self.assertNotIn("raw private detail", json.dumps(result))
        oversized = urllib.error.HTTPError(
            bench.API_URL, 403, "Forbidden", {"X-Request-Id": "req-safe"},
            io.BytesIO(b"x" * (bench.MAX_HTTP_ERROR_BODY_BYTES + 1)),
        )
        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            side_effect=oversized,
        ):
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertEqual(result["request_id"], "req-safe")
        self.assertNotIn("provider_error_message", result)

    def test_successful_response_records_header_and_body_timings(self):
        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            return_value=Response(),
        ):
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertTrue(result["passed"])
        self.assertIsInstance(result["response_headers_ms"], int)
        self.assertIsInstance(result["response_body_ms"], int)
        self.assertIsNone(result["failure_phase"])

    def test_duplicate_keys_in_provider_response_are_rejected(self):
        class DuplicateEnvelope(Response):
            def read(self, size=-1):
                return b'{"choices":[],"choices":[]}'

        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            return_value=DuplicateEnvelope(),
        ):
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertEqual(result["error"], "invalid_response_json")
        self.assertFalse(result["passed"])

    def test_nonstandard_json_number_in_scene_plan_is_rejected(self):
        class NonstandardPlan(Response):
            def read(self, size=-1):
                payload = {"choices": [{"message": {"content": '{"schema_version":1,"source_script_sha256":"bad","scenes":[],"extra":NaN}'}}]}
                return json.dumps(payload).encode("utf-8")

        with patch(
            "scripts.stickman.scene_benchmark.urllib.request.urlopen",
            return_value=NonstandardPlan(),
        ):
            result = bench.evaluate_one(bench.CANDIDATE_MODELS[0], "secret")
        self.assertEqual(result["error"], "scene_plan_validation_failed")
        self.assertFalse(result["schema_valid"])
        self.assertIsNone(result["metrics"])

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
                "error": "scene_plan_validation_failed",
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            report_path = directory + "/benchmark-report.json"
            with patch("scripts.stickman.scene_benchmark.run_benchmark", return_value={
                "diagnostic": "stickman_scene_planning_benchmark",
                "expected_models": list(bench.CANDIDATE_MODELS),
                "results": results,
            }):
                with patch("builtins.print"):
                    code = bench.main(["--report-path", report_path])
            with open(report_path, encoding="utf-8") as handle:
                saved = json.load(handle)
        self.assertEqual(code, 1)
        self.assertTrue(saved["completed"])
        self.assertFalse(saved["all_candidates_passed"])
        self.assertEqual(len(saved["results"]), 2)

    def test_cli_returns_zero_only_when_both_candidates_pass(self):
        passing_results = [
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
            report_path = directory + "/benchmark-report.json"
            with patch("scripts.stickman.scene_benchmark.run_benchmark", return_value={
                "diagnostic": "stickman_scene_planning_benchmark",
                "expected_models": list(bench.CANDIDATE_MODELS),
                "results": passing_results,
            }):
                with patch("builtins.print"):
                    code = bench.main(["--report-path", report_path])
            with open(report_path, encoding="utf-8") as handle:
                saved = json.load(handle)
        self.assertEqual(code, 0)
        self.assertTrue(saved["all_candidates_passed"])


    def test_provider_error_redacts_bearer_and_named_credentials(self):
        details = bench._provider_error_details(
            json.dumps({"error": {"message":
                "Authorization: Bearer bearer-secret-123 api_key=another-secret access_token=third-secret"
            }}).encode("utf-8"),
            "unused-key",
        )
        message = details["provider_error_message"]
        self.assertNotIn("bearer-secret-123", message)
        self.assertNotIn("another-secret", message)
        self.assertNotIn("third-secret", message)
        self.assertEqual(message.count("[REDACTED]"), 3)


if __name__ == "__main__": unittest.main()
