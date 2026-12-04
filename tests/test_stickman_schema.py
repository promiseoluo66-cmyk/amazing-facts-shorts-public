"""Contract tests for the visual-only Stickman Engine JSON Schema."""
import unittest

from scripts.stickman.schema import SCHEMA_VERSION, load_scene_schema

try:
    from jsonschema import Draft202012Validator
except ImportError:  # The schema loader and structural tests remain stdlib-only.
    Draft202012Validator = None


def valid_document():
    return {
        "schema_version": 1,
        "source_script_sha256": "a" * 64,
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
                "props": [
                    {"kind": "heart", "x": 0.7, "y": 0.4, "scale": 0.8, "color": "accent"}
                ],
                "connectors": [],
            }
            for index in range(7)
        ],
    }


class StickmanSceneSchemaTests(unittest.TestCase):
    def setUp(self):
        self.schema = load_scene_schema()

    def test_schema_uses_draft_2020_12_and_version_one(self):
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(self.schema["properties"]["schema_version"]["const"], SCHEMA_VERSION)

    def test_root_and_nested_objects_reject_unknown_properties(self):
        self.assertIs(self.schema["additionalProperties"], False)
        for name in ("scene", "character", "prop", "connector"):
            self.assertIs(self.schema["$defs"][name]["additionalProperties"], False)

    def test_scene_count_and_visual_resource_limits_are_bounded(self):
        scenes = self.schema["properties"]["scenes"]
        self.assertEqual((scenes["minItems"], scenes["maxItems"]), (7, 9))
        scene = self.schema["$defs"]["scene"]["properties"]
        self.assertEqual(scene["characters"]["maxItems"], 3)
        self.assertEqual(scene["props"]["maxItems"], 8)
        self.assertEqual(scene["connectors"]["maxItems"], 8)

    def test_model_output_has_no_free_form_text_or_executable_fields(self):
        scene_properties = self.schema["$defs"]["scene"]["properties"]
        self.assertNotIn("narration", self.schema["properties"])
        self.assertNotIn("caption", scene_properties)
        self.assertNotIn("text", scene_properties)
        self.assertNotIn("url", scene_properties)
        self.assertNotIn("code", scene_properties)
        self.assertNotIn("svg", scene_properties)

    @unittest.skipUnless(Draft202012Validator is not None, "jsonschema package is not installed in this environment")
    def test_schema_is_valid_and_accepts_a_valid_scene_plan(self):
        Draft202012Validator.check_schema(self.schema)
        errors = list(Draft202012Validator(self.schema).iter_errors(valid_document()))
        self.assertEqual(errors, [])

    @unittest.skipUnless(Draft202012Validator is not None, "jsonschema package is not installed in this environment")
    def test_schema_rejects_unapproved_text_and_unknown_visual_instructions(self):
        validator = Draft202012Validator(self.schema)
        extra_root_field = valid_document()
        extra_root_field["narration"] = "Model-authored narration"
        self.assertTrue(list(validator.iter_errors(extra_root_field)))

        extra_scene_field = valid_document()
        extra_scene_field["scenes"][0]["caption"] = "Invented claim"
        self.assertTrue(list(validator.iter_errors(extra_scene_field)))

        unknown_prop = valid_document()
        unknown_prop["scenes"][0]["props"][0]["kind"] = "arbitrary_external_asset"
        self.assertTrue(list(validator.iter_errors(unknown_prop)))

    @unittest.skipUnless(Draft202012Validator is not None, "jsonschema package is not installed in this environment")
    def test_schema_rejects_out_of_range_coordinates_and_oversized_scene_lists(self):
        validator = Draft202012Validator(self.schema)
        bad_coordinate = valid_document()
        bad_coordinate["scenes"][0]["characters"][0]["x"] = 1.2
        self.assertTrue(list(validator.iter_errors(bad_coordinate)))

        too_many_scenes = valid_document()
        too_many_scenes["scenes"].extend(
            dict(too_many_scenes["scenes"][-1]) for _ in range(3)
        )
        self.assertEqual(len(too_many_scenes["scenes"]), 10)
        self.assertTrue(list(validator.iter_errors(too_many_scenes)))


if __name__ == "__main__":
    unittest.main()
