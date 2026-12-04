import base64
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import clip_judge


class GroqVisionTests(unittest.TestCase):
    def make_groq(self):
        client = clip_judge.GroqJudge.__new__(clip_judge.GroqJudge)
        client.key = "test-key"
        client.models = [clip_judge.MODEL_ID]
        client.calls = 0
        client.failures = 0
        client.note = ""
        client.used_model = ""
        return client

    def test_model_access_check_confirms_qwen_vision_is_listed(self):
        client = self.make_groq()
        with patch.object(clip_judge, "http_json", return_value=(200, {"data": [{"id": clip_judge.MODEL_ID}]})) as request:
            self.assertTrue(client.check_model_access())
        self.assertEqual(request.call_args.args[0], clip_judge.GROQ_MODELS)
        self.assertEqual(request.call_args.kwargs["headers"], {"Authorization": "Bearer test-key"})

    def test_model_access_403_preserves_provider_error_details(self):
        client = self.make_groq()
        response = {"error": {
            "type": "permissions_error",
            "code": "model_permission_blocked_project",
            "message": "The model is blocked at the project level."
        }}
        with patch.object(clip_judge, "http_json", return_value=(403, response)):
            self.assertFalse(client.check_model_access())
        self.assertIn("HTTP 403", client.note)
        self.assertIn("model_permission_blocked_project", client.note)
        self.assertIn("blocked at the project level", client.note)

    def test_judge_sends_preview_as_groq_image_url_and_parses_approval(self):
        client = self.make_groq()
        response = {"choices": [{"message": {"content": '{"best": 1, "reason": "A real flamingo is visible"}'}}]}
        with tempfile.NamedTemporaryFile(suffix=".jpg") as image_file:
            image_file.write(b"sample-jpeg-bytes")
            image_file.flush()
            with patch.object(clip_judge, "http_json", return_value=(200, response)) as request:
                result = client.judge(
                    "Flamingos", "The bird wades through shallow water.", "flamingo in water",
                    [{"image": image_file.name, "tags": "bird, water"}]
                )
        self.assertEqual(result["best"], 1)
        self.assertIn("real flamingo", result["reason"])
        url, payload, headers, timeout = request.call_args.args
        self.assertEqual(url, clip_judge.GROQ_CHAT)
        self.assertEqual(payload["model"], clip_judge.MODEL_ID)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(headers, {"Authorization": "Bearer test-key"})
        image_content = payload["messages"][0]["content"]
        image_item = next(item for item in image_content if item.get("type") == "image_url")
        self.assertTrue(image_item["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(base64.b64decode(image_item["image_url"]["url"].split(",", 1)[1]), b"sample-jpeg-bytes")
        self.assertEqual(client.used_model, clip_judge.MODEL_ID)

    def test_improved_searches_use_groq_and_filter_repeated_phrases(self):
        client = self.make_groq()
        response = {"choices": [{"message": {"content": '{"queries":["flowing lava","Molten lava","molten lava","volcanic eruption"]}'}}]}
        with patch.object(clip_judge, "http_json", return_value=(200, response)) as request:
            result = client.improve_queries(
                "Why volcanoes glow", "The lava is extremely hot.", "flowing lava",
                "The preview showed a barbecue grill instead of volcanic lava",
                ["flowing lava", "volcano"]
            )
        self.assertEqual(result, ["Molten lava", "volcanic eruption"])
        self.assertEqual(request.call_args.args[0], clip_judge.GROQ_CHAT)
        self.assertIn("barbecue grill", request.call_args.args[1]["messages"][0]["content"])
        self.assertEqual(client.calls, 1)

    def test_rate_limit_retries_once_then_fails_closed(self):
        client = self.make_groq()
        with tempfile.NamedTemporaryFile(suffix=".jpg") as image_file:
            image_file.write(b"image")
            image_file.flush()
            with patch.object(clip_judge, "http_json", return_value=(429, {"error": {"message": "rate limited"}})) as request, \
                 patch.object(clip_judge.time, "sleep") as sleeper:
                result = client.judge("Topic", "Sentence", "visual", [{"image": image_file.name, "tags": ""}])
        self.assertIsNone(result)
        self.assertEqual(request.call_count, 2)
        sleeper.assert_called_once_with(clip_judge.RATE_LIMIT_WAIT_SECONDS)
        self.assertIn("rate limit persisted", client.note)
        self.assertEqual(client.calls, 2)

    def test_retries_temporary_503_once_then_succeeds(self):
        client = self.make_groq()
        response = {"choices": [{"message": {"content": '{"best": 1, "reason": "matches"}'}}]}
        with tempfile.NamedTemporaryFile(suffix=".jpg") as image_file:
            image_file.write(b"image")
            image_file.flush()
            with patch.object(clip_judge, "http_json", side_effect=[(503, {"error": {"message": "overloaded"}}), (200, response)]) as request, \
                 patch.object(clip_judge.time, "sleep") as sleeper:
                result = client.judge("Topic", "Sentence", "visual", [{"image": image_file.name, "tags": "subject"}])
        self.assertEqual(result["best"], 1)
        self.assertEqual(request.call_count, 2)
        sleeper.assert_called_once_with(clip_judge.TRANSIENT_WAIT_SECONDS)
        self.assertEqual(client.failures, 0)

    def test_http_json_preserves_safe_headers_and_non_json_error_body(self):
        class FakeResponse:
            status = 502
            headers = {
                "Content-Type": "text/plain",
                "X-Request-Id": "request-123",
                "Retry-After": "4",
                "Set-Cookie": "must-not-be-logged",
            }

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b"upstream gateway failure"

        with patch.object(clip_judge.urllib.request, "urlopen", return_value=FakeResponse()):
            code, response = clip_judge.http_json("https://example.invalid/test")

        self.assertEqual(code, 502)
        self.assertEqual(response["_raw_body"], "upstream gateway failure")
        self.assertEqual(clip_judge.LAST_HTTP_DIAGNOSTICS["headers"]["x-request-id"], "request-123")
        self.assertEqual(clip_judge.LAST_HTTP_DIAGNOSTICS["headers"]["retry-after"], "4")
        self.assertGreaterEqual(clip_judge.LAST_HTTP_DIAGNOSTICS["latency_ms"], 0)
        self.assertNotIn("set-cookie", clip_judge.LAST_HTTP_DIAGNOSTICS["headers"])

    def test_missing_key_is_unavailable_and_blocks(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": ""}):
            client = clip_judge.GroqJudge()
        self.assertFalse(client.available)
        self.assertEqual(client.note, "no GROQ_API_KEY")

    def test_per_video_call_budget_is_respected(self):
        client = self.make_groq()
        client.calls = clip_judge.MAX_GROQ_CALLS
        self.assertFalse(client.available)
        self.assertIsNone(client.judge("Topic", "Sentence", "visual", [{"image": "unused", "tags": ""}]))


if __name__ == "__main__":
    unittest.main()
