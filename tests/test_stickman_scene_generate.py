"""Offline tests for compact Scene Generation V2; all model calls are mocked."""
import hashlib
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from scripts.stickman import scene_generate as gen
from scripts.stickman.validate import validate_scene_plan, SceneValidationError


def approved_script():
    scenes = [
        {"text": "Fact sentence %d." % i, "visual": "Show a useful visual for fact %d." % i}
        for i in range(7)
    ]
    return {"title": "Test", "narration": " ".join(s["text"] for s in scenes), "scenes": scenes}


def decisions(script):
    return {"scenes": [
        {"i": i, "bg": "paper", "l": "center", "c": "static", "m": "none",
         "a": True, "pose": "explaining", "face": "curious",
         "p": ["book", "lightning"], "x": ["arrow"]}
        for i, _ in enumerate(script["scenes"])
    ]}


class FakeResponse:
    status = 200
    def __init__(self, content, served_model=None, headers=None):
        self.content = content
        self.served_model = served_model
        self.headers = headers or {}
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, size=-1):
        payload = {
            "choices": [{"message": {"content": self.content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 140, "completion_tokens": 180, "total_tokens": 320},
        }
        if self.served_model is not None:
            payload["model"] = self.served_model
        return json.dumps(payload).encode("utf-8")[:size]


class SceneGenerationV2Tests(unittest.TestCase):
    def setUp(self):
        self.script = approved_script()
        self.raw = (json.dumps(self.script, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        self.digest = hashlib.sha256(self.raw).hexdigest()

    def test_compact_prompt_uses_only_script_scene_text_and_visual_hints(self):
        payload = gen.build_request_payload(self.script, gen.ALLOWED_MODELS[0])
        user = json.loads(payload["messages"][1]["content"])
        self.assertEqual(set(user), {"scenes", "decision_schema"})
        self.assertEqual(user["scenes"][0], {"i": 0, "t": self.script["scenes"][0]["text"],
                                             "v": self.script["scenes"][0]["visual"]})
        self.assertNotIn("narration", user)
        self.assertNotIn("source_script_sha256", user)
        self.assertLess(len(payload["messages"][1]["content"]), 5000)
        self.assertEqual(payload["max_tokens"], gen.MAX_COMPLETION_TOKENS)

    def test_invalid_script_narration_is_rejected_before_network_request(self):
        broken = json.loads(json.dumps(self.script))
        broken["narration"] = "A different narration."
        with self.assertRaisesRegex(SceneValidationError, "does not match narration"):
            gen.build_request_payload(broken, gen.ALLOWED_MODELS[0])

    def test_oversized_visual_hint_is_rejected_before_request_construction(self):
        broken = json.loads(json.dumps(self.script))
        broken["scenes"][0]["visual"] = "x" * (gen.MAX_VISUAL_HINT_CHARS + 1)
        with self.assertRaisesRegex(SceneValidationError, "visual hint exceeds"):
            gen.build_request_payload(broken, gen.ALLOWED_MODELS[0])

    def test_compact_decisions_expand_to_production_scene_schema_and_validate(self):
        plan = gen.materialize_scene_plan(decisions(self.script), self.script, self.digest)
        summary = validate_scene_plan(plan, self.script, self.digest)
        self.assertEqual(summary["verdict"], "pass")
        self.assertEqual(len(plan["scenes"]), 7)
        self.assertEqual(plan["scenes"][0]["props"][0]["kind"], "book")
        self.assertEqual(plan["scenes"][0]["connectors"][0]["kind"], "arrow")
        self.assertEqual(plan["scenes"][0]["characters"][0]["pose"], "explaining")
        self.assertEqual(plan["source_script_sha256"], self.digest)

    def test_python_supplies_positions_and_optional_visual_defaults(self):
        data = decisions(self.script)
        data["scenes"][0].update({"l": "left_right", "a": False, "p": ["sun"] , "x": []})
        plan = gen.materialize_scene_plan(data, self.script, self.digest)
        scene = plan["scenes"][0]
        self.assertEqual(scene["characters"], [])
        self.assertEqual(scene["props"][0]["x"], 0.32)
        self.assertEqual(scene["props"][0]["y"], 0.5)

    def test_rejects_missing_or_reordered_scene_decisions(self):
        data = decisions(self.script)
        data["scenes"].pop()
        with self.assertRaisesRegex(SceneValidationError, "exactly one decision"):
            gen.materialize_scene_plan(data, self.script, self.digest)
        data = decisions(self.script)
        data["scenes"][0]["i"], data["scenes"][1]["i"] = 1, 0
        with self.assertRaisesRegex(SceneValidationError, "indices"):
            gen.materialize_scene_plan(data, self.script, self.digest)

    def test_rejects_unknown_fields_props_and_scenes_without_visuals(self):
        for mutate in (
            lambda d: d["scenes"][0].update({"caption": "invented"}),
            lambda d: d["scenes"][0].update({"p": ["not_a_prop"]}),
            lambda d: d["scenes"][0].update({"a": False, "p": []}),
        ):
            data = decisions(self.script)
            mutate(data)
            with self.subTest(data=data["scenes"][0]):
                with self.assertRaises(SceneValidationError):
                    gen.materialize_scene_plan(data, self.script, self.digest)

    def test_rejects_more_connectors_than_available_prop_links(self):
        data = decisions(self.script)
        data["scenes"][0]["p"] = ["book", "lightning"]
        data["scenes"][0]["x"] = ["arrow", "dotted_arrow"]
        with self.assertRaisesRegex(SceneValidationError, "Connector count"):
            gen.materialize_scene_plan(data, self.script, self.digest)

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_invalid_script_hash_is_rejected_before_network(self, open_url):
        with self.assertRaises(ValueError):
            gen.generate_scene_plan(
                self.script, "z" * 64, api_key="key", model=gen.ALLOWED_MODELS[0]
            )
        open_url.assert_not_called()

    def test_generated_plan_never_changes_approved_script(self):
        original = json.dumps(self.script, sort_keys=True)
        gen.materialize_scene_plan(decisions(self.script), self.script, self.digest)
        self.assertEqual(json.dumps(self.script, sort_keys=True), original)

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_one_mocked_request_returns_valid_plan_and_safe_usage(self, open_url):
        open_url.return_value = FakeResponse(json.dumps(decisions(self.script)))
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="fake-key", model=gen.ALLOWED_MODELS[0]
        )
        self.assertEqual(open_url.call_count, 1)
        self.assertEqual(validate_scene_plan(plan, self.script, self.digest)["verdict"], "pass")
        self.assertTrue(report["plan_valid"])
        self.assertIsNone(report["failure_stage"])
        self.assertEqual(report["usage"]["completion_tokens"], 180)
        self.assertNotIn("fake-key", json.dumps(report))
        request = open_url.call_args.args[0]
        sent = json.loads(request.data)
        self.assertEqual(sent["max_tokens"], gen.MAX_COMPLETION_TOKENS)
        self.assertEqual(request.get_header("Authorization"), "Bearer fake-key")

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_exact_model_mode_uses_production_proxy_and_records_served_model(self, open_url):
        model = gen.ALLOWED_MODELS[0]
        open_url.return_value = FakeResponse(json.dumps(decisions(self.script)), served_model=model)
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=model,
            require_exact_model=True,
        )
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, gen.API_URL)
        self.assertEqual(request.full_url, "https://wekoya-api.wekoya.tech/v1/chat/completions")
        self.assertIsNotNone(plan)
        self.assertEqual(report["served_model"], model)
        self.assertTrue(report["model_match"])

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_exact_model_mode_rejects_provider_fallback_substitution(self, open_url):
        model = gen.ALLOWED_MODELS[0]
        open_url.return_value = FakeResponse(
            json.dumps(decisions(self.script)), served_model="other/model"
        )
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=model,
            require_exact_model=True,
        )
        self.assertIsNone(plan)
        self.assertFalse(report["plan_valid"])
        self.assertEqual(report["error"], "unexpected_served_model")
        self.assertEqual(report["served_model"], "other/model")
        self.assertFalse(report["model_match"])

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_report_keeps_safe_request_id_and_retry_after_metadata(self, open_url):
        model = gen.ALLOWED_MODELS[0]
        open_url.return_value = FakeResponse(
            json.dumps(decisions(self.script)),
            served_model=model,
            headers={"X-Request-Id": "req-abc_123", "Retry-After": "45"},
        )
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=model,
            require_exact_model=True,
        )
        self.assertIsNotNone(plan)
        self.assertEqual(report["request_id"], "req-abc_123")
        self.assertEqual(report["retry_after_seconds"], 45)

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_http_403_is_classified_without_leaking_provider_body(self, open_url):
        body = json.dumps({
            "error": {"code": "account_access_denied", "message": "private details"}
        }).encode("utf-8")
        open_url.side_effect = urllib.error.HTTPError(
            gen.API_URL, 403, "Forbidden",
            {"X-Request-Id": "req-forbidden-1"}, io.BytesIO(body)
        )
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key",
            model=gen.ALLOWED_MODELS[0], require_exact_model=True,
        )
        self.assertIsNone(plan)
        self.assertEqual(report["http_status"], 403)
        self.assertEqual(report["error"], "http_error")
        self.assertEqual(report["http_error_category"], "authentication_or_access")
        self.assertEqual(report["provider_error_code"], "account_access_denied")
        self.assertEqual(report["failure_stage"], "provider_http_response")
        self.assertEqual(report["request_id"], "req-forbidden-1")
        self.assertNotIn("private details", json.dumps(report))

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_invalid_model_is_rejected_before_network(self, open_url):
        with self.assertRaises(ValueError):
            gen.generate_scene_plan(self.script, self.digest, api_key="key", model="unknown/model")
        open_url.assert_not_called()

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_malformed_model_output_is_safely_rejected(self, open_url):
        open_url.return_value = FakeResponse('{"scenes":')
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=gen.ALLOWED_MODELS[0]
        )
        self.assertIsNone(plan)
        self.assertFalse(report["plan_valid"])
        self.assertEqual(report["error"], "invalid_model_decisions")


    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_complete_markdown_json_fence_is_normalized_without_relaxing_schema(self, open_url):
        fenced = "```json\n" + json.dumps(decisions(self.script)) + "\n```"
        open_url.return_value = FakeResponse(fenced)
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=gen.ALLOWED_MODELS[0]
        )
        self.assertIsNotNone(plan)
        self.assertTrue(report["plan_valid"])
        self.assertIsNone(report["decision_diagnostic"])

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_markdown_fence_does_not_allow_extra_fields(self, open_url):
        invalid = decisions(self.script)
        invalid["scenes"][0]["unapproved"] = True
        open_url.return_value = FakeResponse(
            "```json\n" + json.dumps(invalid) + "\n```"
        )
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=gen.ALLOWED_MODELS[0]
        )
        self.assertIsNone(plan)
        self.assertEqual(report["decision_diagnostic"]["stage"], "compact_schema")
        self.assertEqual(report["decision_diagnostic"]["path"], "$.scenes[0]")
        self.assertEqual(report["decision_diagnostic"]["rule"], "additionalProperties")

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_malformed_json_reports_safe_line_and_column(self, open_url):
        open_url.return_value = FakeResponse('{"scenes":')
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=gen.ALLOWED_MODELS[0]
        )
        self.assertIsNone(plan)
        self.assertEqual(report["decision_diagnostic"]["stage"], "json_parse")
        self.assertEqual(report["decision_diagnostic"]["reason"], "malformed_json")
        self.assertIsInstance(report["decision_diagnostic"]["line"], int)
        self.assertNotIn('{"scenes":', json.dumps(report))

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_fence_with_surrounding_prose_is_not_normalized(self, open_url):
        open_url.return_value = FakeResponse(
            "Here is JSON:\n```json\n" + json.dumps(decisions(self.script)) + "\n```"
        )
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=gen.ALLOWED_MODELS[0]
        )
        self.assertIsNone(plan)
        self.assertEqual(report["decision_diagnostic"]["reason"], "malformed_json")

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_timeout_while_opening_request_reports_header_wait_phase(self, open_url):
        open_url.side_effect = urllib.error.URLError(TimeoutError("private timeout detail"))
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=gen.ALLOWED_MODELS[0]
        )
        self.assertIsNone(plan)
        self.assertEqual(report["error"], "network_timeout")
        self.assertEqual(report["failure_stage"], "opening_connection_or_waiting_for_headers")
        self.assertEqual(report["http_status"], None)
        self.assertNotIn("private timeout detail", json.dumps(report))
        self.assertEqual(open_url.call_count, 1)

    @patch("scripts.stickman.scene_generate.urllib.request.urlopen")
    def test_timeout_while_reading_body_reports_body_read_phase(self, open_url):
        class BodyTimeoutResponse(FakeResponse):
            def read(self, size=-1):
                raise TimeoutError("private body timeout")
        open_url.return_value = BodyTimeoutResponse(json.dumps(decisions(self.script)))
        plan, report = gen.generate_scene_plan(
            self.script, self.digest, api_key="key", model=gen.ALLOWED_MODELS[0]
        )
        self.assertIsNone(plan)
        self.assertEqual(report["error"], "network_timeout")
        self.assertEqual(report["failure_stage"], "reading_response_body")
        self.assertEqual(report["http_status"], 200)
        self.assertNotIn("private body timeout", json.dumps(report))
        self.assertEqual(open_url.call_count, 1)


if __name__ == "__main__":
    unittest.main()
