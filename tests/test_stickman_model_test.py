"""Offline tests for the one-shot GonkaRouter diagnostic client."""
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from scripts.stickman import model_test


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return self.payload[:size]


def provider_payload(content='{"ok":true}', usage=None):
    data = {
        "choices": [{"message": {"content": content}}],
    }
    if usage is not None:
        data["usage"] = usage
    return json.dumps(data).encode("utf-8")


class StickmanModelTestTests(unittest.TestCase):
    def test_candidate_allow_list_contains_only_remaining_models(self):
        self.assertEqual(len(model_test.CANDIDATE_MODELS), 2)
        self.assertIn("deepseek-ai/DeepSeek-V4-Flash-0731", model_test.CANDIDATE_MODELS)
        self.assertIn("zai-org/GLM-5.3-Flash", model_test.CANDIDATE_MODELS)

    def test_retired_minimax_model_is_rejected_before_network_call(self):
        with patch("scripts.stickman.model_test.urllib.request.urlopen") as call:
            with self.assertRaises(ValueError):
                model_test.test_model("MiniMaxAI/MiniMax-M2.7", "secret")
            call.assert_not_called()

    def test_rejects_unknown_model_before_network_call(self):
        with patch("scripts.stickman.model_test.urllib.request.urlopen") as call:
            with self.assertRaises(ValueError):
                model_test.test_model("unapproved/model", "secret")
            call.assert_not_called()

    def test_rejects_missing_key_before_network_call(self):
        with patch("scripts.stickman.model_test.urllib.request.urlopen") as call:
            with self.assertRaises(ValueError):
                model_test.test_model(model_test.CANDIDATE_MODELS[0], "")
            call.assert_not_called()

    @patch("scripts.stickman.model_test.urllib.request.urlopen")
    def test_successful_request_is_valid_and_reports_safe_usage(self, open_url):
        open_url.return_value = FakeResponse(provider_payload(
            usage={"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}
        ))
        result = model_test.test_model(model_test.CANDIDATE_MODELS[0], "secret-key")
        self.assertTrue(result["accepted"])
        self.assertTrue(result["response_valid"])
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["usage"]["total_tokens"], 17)
        self.assertNotIn("secret-key", json.dumps(result))
        self.assertEqual(open_url.call_count, 1)
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, model_test.API_URL)
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-key")
        self.assertEqual(json.loads(request.data)["model"], model_test.CANDIDATE_MODELS[0])

    @patch("scripts.stickman.model_test.urllib.request.urlopen")
    def test_malformed_model_content_is_not_valid(self, open_url):
        open_url.return_value = FakeResponse(provider_payload("not-json"))
        result = model_test.test_model(model_test.CANDIDATE_MODELS[0], "key")
        self.assertTrue(result["accepted"])
        self.assertFalse(result["response_valid"])
        self.assertEqual(result["error"], "unexpected_model_output")

    @patch("scripts.stickman.model_test.urllib.request.urlopen")
    def test_http_error_records_status_without_provider_body(self, open_url):
        open_url.side_effect = urllib.error.HTTPError(
            model_test.API_URL, 404, "not found", {}, io.BytesIO(b"secret provider detail")
        )
        result = model_test.test_model(model_test.CANDIDATE_MODELS[0], "key")
        self.assertEqual(result["http_status"], 404)
        self.assertFalse(result["accepted"])
        self.assertNotIn("secret provider detail", json.dumps(result))
        self.assertEqual(open_url.call_count, 1)

    @patch("scripts.stickman.model_test.urllib.request.urlopen")
    def test_network_error_is_sanitized(self, open_url):
        open_url.side_effect = urllib.error.URLError("private network detail")
        result = model_test.test_model(model_test.CANDIDATE_MODELS[0], "key")
        self.assertEqual(result["error"], "network_error")
        self.assertNotIn("private network detail", json.dumps(result))

    @patch("scripts.stickman.model_test.test_model")
    def test_comparison_calls_each_model_exactly_once_even_if_one_fails(self, test_one):
        test_one.side_effect = [
            {"model": model_test.CANDIDATE_MODELS[0], "accepted": True},
            {"model": model_test.CANDIDATE_MODELS[1], "accepted": False},
        ]
        report = model_test.run_comparison("key")
        self.assertEqual(test_one.call_count, 2)
        self.assertEqual(
            [call.args[0] for call in test_one.call_args_list],
            list(model_test.CANDIDATE_MODELS),
        )
        self.assertEqual(len(report["results"]), 2)
        self.assertEqual(
            report["request_policy"], "exactly_one_request_per_model_no_retries"
        )

    @patch("scripts.stickman.model_test.test_model")
    def test_comparison_stops_before_requests_when_key_missing(self, test_one):
        with patch.dict("os.environ", {"GONKA_API_KEY": ""}):
            with self.assertRaises(ValueError):
                model_test.run_comparison()
        test_one.assert_not_called()


    @patch("scripts.stickman.model_test.run_comparison")
    def test_cli_prints_only_safe_json_report(self, run):
        run.return_value = {
            "diagnostic": "stickman_gonka_model_comparison",
            "request_policy": "exactly_one_request_per_model_no_retries",
            "results": [{"model": "candidate", "accepted": True}],
        }
        with patch("builtins.print") as output:
            self.assertEqual(model_test.main(), 0)
        printed = output.call_args.args[0]
        parsed = json.loads(printed)
        self.assertTrue(parsed["completed"])
        self.assertNotIn("raw_response", printed)

    @patch("scripts.stickman.model_test.run_comparison")
    def test_cli_sanitizes_missing_key_error(self, run):
        run.side_effect = ValueError("GONKA_API_KEY is missing")
        with patch("builtins.print") as output:
            self.assertEqual(model_test.main(), 2)
        parsed = json.loads(output.call_args.args[0])
        self.assertEqual(parsed["error"], "configuration_error")
        self.assertNotIn("GONKA_API_KEY", output.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
