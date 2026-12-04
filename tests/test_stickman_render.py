"""Offline tests for Stickman Engine rendering and timing."""
import unittest

from scripts.stickman import render


class StickmanRenderTests(unittest.TestCase):
    def setUp(self):
        self.script = {"narration": "Alpha fact. Beta fact.", "scenes": [
            {"text": "Alpha fact.", "visual": "A simple example"},
            {"text": "Beta fact.", "visual": "Another example"},
        ]}
        self.words = [
            {"word": "Alpha", "start": 0.0, "end": 0.4},
            {"word": "fact.", "start": 0.4, "end": 0.9},
            {"word": "Beta", "start": 1.1, "end": 1.5},
            {"word": "fact.", "start": 1.5, "end": 2.0},
        ]
        self.plan = {"scenes": [
            {"script_scene_index": 0, "background": "paper", "layout": "center",
             "camera": "static", "motion": "none", "characters": [], "props": [], "connectors": []},
            {"script_scene_index": 1, "background": "night", "layout": "wide",
             "camera": "zoom_in", "motion": "subtle_bob", "characters": [], "props": [], "connectors": []},
        ]}

    def test_scene_intervals_follow_approved_script_words(self):
        intervals = render.scene_intervals(self.script, self.words)
        self.assertEqual(intervals, [(0.0, 0.9), (1.1, 2.0)])

    def test_scene_intervals_reject_overlapping_word_times(self):
        changed = [dict(item) for item in self.words]
        changed[2]["start"] = 0.5
        changed[2]["end"] = 1.0
        with self.assertRaises(render.RenderError):
            render.scene_intervals(self.script, changed)

    def test_timeline_preserves_pauses_and_extends_last_scene_to_audio_end(self):
        intervals = render.fit_scene_intervals([(0.0, 0.9), (1.1, 2.0)], 2.5)
        self.assertEqual(intervals, [(0.0, 1.1), (1.1, 2.5)])

    def test_timeline_rejects_audio_that_ends_before_approved_narration(self):
        with self.assertRaises(render.RenderError):
            render.fit_scene_intervals([(0.0, 0.9), (1.1, 2.0)], 1.8)

    def test_output_profile_is_fixed_to_shorts_contract(self):
        with self.assertRaises(render.RenderError):
            render.validate_output_profile(720, 1280, 30)
        render.validate_output_profile(1080, 1920, 30)

    def test_scene_intervals_reject_extra_words_after_approved_narration(self):
        extra = self.words + [{"word": "Extra", "start": 2.1, "end": 2.3}]
        with self.assertRaises(render.RenderError):
            render.scene_intervals(self.script, extra)

    def test_scene_intervals_reject_missing_or_reordered_words(self):
        with self.assertRaises(render.RenderError):
            render.scene_intervals(self.script, self.words[:2])
        changed = [dict(item) for item in self.words]
        changed[0]["word"] = "Wrong"
        with self.assertRaises(render.RenderError):
            render.scene_intervals(self.script, changed)

    def test_scene_image_is_rgb_and_exact_target_size(self):
        from PIL import Image
        image = render.render_scene_image(self.plan["scenes"][0], self.script["scenes"][0], 360, 640)
        self.assertIsInstance(image, Image.Image)
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (360, 640))
        sampled = {image.getpixel((x, y)) for x in range(0, image.width, 10) for y in range(0, image.height, 10)}
        self.assertGreater(len(sampled), 8)

    def test_ffmpeg_filter_uses_fixed_fps_and_valid_camera_presets(self):
        filt = render.camera_filter(self.plan["scenes"][1], 60, 360, 640, 30)
        self.assertIn("zoompan", filt)
        self.assertIn("fps=30", filt)
        self.assertIn("s=360x640", filt)
        self.assertNotIn("eval", filt.lower())

    def test_pan_camera_uses_overscan_so_the_pan_is_visible(self):
        scene = dict(self.plan["scenes"][0], camera="pan_left")
        filt = render.camera_filter(scene, 60, 360, 640, 30)
        self.assertIn("1.08", filt)
        self.assertIn("iw-iw/zoom", filt)

    def test_subtle_bob_has_vertical_overscan(self):
        scene = dict(self.plan["scenes"][0], motion="subtle_bob")
        filt = render.camera_filter(scene, 60, 360, 640, 30)
        self.assertIn("1.025", filt)

    def test_unknown_camera_is_rejected(self):
        scene = dict(self.plan["scenes"][0], camera="run arbitrary command")
        with self.assertRaises(render.RenderError):
            render.camera_filter(scene, 60, 360, 640, 30)


    def test_domain_specific_props_do_not_fall_back_to_generic_placeholder(self):
        from PIL import Image, ImageDraw
        import json
        from pathlib import Path
        schema_path = Path(__file__).parents[1] / "scripts" / "stickman" / "scene.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        domain_props = schema["$defs"]["prop"]["properties"]["kind"]["enum"]

        def render_prop(kind):
            image = Image.new("RGB", (240, 240), "white")
            render._draw_prop(ImageDraw.Draw(image), {
                "kind": kind, "x": 0.5, "y": 0.5, "scale": 1.0,
            }, 240, 240)
            return image.tobytes()

        image = Image.new("RGB", (240, 240), "white")
        draw = ImageDraw.Draw(image)
        radius = 42 * 240 / 1080
        draw.rounded_rectangle((120-radius, 120-radius*.7, 120+radius, 120+radius*.7),
                               radius=max(5, int(radius*.2)), fill=render.ACCENT,
                               outline=render.INK, width=3)
        draw.line((120-radius*.5, 120, 120+radius*.5, 120), fill="white", width=4)
        draw.line((120, 120-radius*.35, 120, 120+radius*.35), fill="white", width=4)
        generic = image.tobytes()
        for kind in domain_props:
            with self.subTest(kind=kind):
                self.assertNotEqual(
                    render_prop(kind), generic,
                    "%s is still rendered as the generic placeholder" % kind,
                )
        with self.assertRaises(render.RenderError):
            render_prop("not_a_schema_prop")

    def test_supported_character_poses_have_distinct_body_geometry(self):
        from PIL import Image, ImageDraw
        poses = ("walking", "swimming", "crouching", "climbing")

        def render_pose(pose):
            image = Image.new("RGB", (360, 420), "white")
            render._draw_character(ImageDraw.Draw(image), {
                "pose": pose, "expression": "neutral", "x": 0.5, "y": 0.8,
                "scale": 1.0, "facing": "right",
            }, 360, 420)
            return image.tobytes()

        standing = render_pose("standing")
        for pose in poses:
            with self.subTest(pose=pose):
                self.assertNotEqual(render_pose(pose), standing)

    def test_facing_direction_changes_character_orientation(self):
        from PIL import Image, ImageDraw

        def render_facing(facing):
            image = Image.new("RGB", (360, 420), "white")
            render._draw_character(ImageDraw.Draw(image), {
                "pose": "standing", "expression": "neutral", "x": 0.5, "y": 0.8,
                "scale": 1.0, "facing": facing,
            }, 360, 420)
            return image.tobytes()

        self.assertNotEqual(render_facing("left"), render_facing("right"))

    def test_non_neutral_expressions_have_visible_facial_features(self):
        from PIL import Image, ImageDraw
        expressions = ("happy", "curious", "surprised", "confused",
                       "worried", "sad", "excited", "thinking")

        def render_expression(expression):
            image = Image.new("RGB", (360, 420), "white")
            render._draw_character(ImageDraw.Draw(image), {
                "pose": "standing", "expression": expression, "x": 0.5, "y": 0.8,
                "scale": 1.0, "facing": "right",
            }, 360, 420)
            return image.tobytes()

        neutral = render_expression("neutral")
        for expression in expressions:
            with self.subTest(expression=expression):
                self.assertNotEqual(render_expression(expression), neutral)


    def test_semantically_different_props_have_different_shapes(self):
        from PIL import Image, ImageDraw

        def render_prop(kind):
            image = Image.new("RGB", (240, 240), "white")
            render._draw_prop(ImageDraw.Draw(image), {
                "kind": kind, "x": 0.5, "y": 0.5, "scale": 1.0,
            }, 240, 240)
            return image.tobytes()

        distinct_pairs = (
            ("gill", "leaf"),
            ("lightning", "flame"),
            ("flame", "ice_crystal"),
            ("coin", "planet"),
            ("mountain", "volcano"),
        )
        for first, second in distinct_pairs:
            with self.subTest(first=first, second=second):
                self.assertNotEqual(render_prop(first), render_prop(second))


    def test_waving_is_not_the_same_pose_as_celebrating(self):
        from PIL import Image, ImageDraw

        def render_pose(pose):
            image = Image.new("RGB", (360, 420), "white")
            render._draw_character(ImageDraw.Draw(image), {
                "pose": pose, "expression": "neutral", "x": 0.5, "y": 0.8,
                "scale": 1.0, "facing": "right",
            }, 360, 420)
            return image.tobytes()

        self.assertNotEqual(render_pose("waving"), render_pose("celebrating"))

    def test_pointing_pose_direction_is_independent_of_facing(self):
        from PIL import Image, ImageDraw

        def render_pose(pose):
            image = Image.new("RGB", (360, 420), "white")
            render._draw_character(ImageDraw.Draw(image), {
                "pose": pose, "expression": "neutral", "x": 0.5, "y": 0.8,
                "scale": 1.0, "facing": "right",
            }, 360, 420)
            return image.tobytes()

        self.assertNotEqual(render_pose("pointing_left"), render_pose("pointing_right"))


class StickmanRenderIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(__import__("shutil").which("ffmpeg") and __import__("shutil").which("ffprobe"),
                         "FFmpeg is required for the end-to-end render test")
    def test_real_mp4_render_passes_stickman_quality_gate(self):
        import hashlib
        import json
        import math
        import shutil
        import struct
        import tempfile
        import wave
        from pathlib import Path
        from scripts.stickman import pipeline

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            texts = ["Fact number one.", "Fact number two.", "Fact number three.",
                     "Fact number four.", "Fact number five.", "Fact number six.",
                     "Fact number seven."]
            script = {"title": "Render test", "narration": " ".join(texts),
                      "scenes": [{"text": t, "visual": "A simple stickman test scene"} for t in texts]}
            script_path = root / "script.json"
            script_path.write_text(json.dumps(script, separators=(",", ":")) + "\n", encoding="utf-8")
            digest = hashlib.sha256(script_path.read_bytes()).hexdigest()
            plan = {"schema_version": 1, "source_script_sha256": digest, "scenes": []}
            words = []
            number_words = ["one", "two", "three", "four", "five", "six", "seven"]
            for index, text in enumerate(texts):
                plan["scenes"].append({
                    "script_scene_index": index, "background": "paper", "layout": "center",
                    "camera": "static", "motion": "none",
                    "characters": [{"pose": "explaining", "expression": "curious",
                                    "x": 0.5, "y": 0.52, "scale": 0.8, "facing": "right"}],
                    "props": [{"kind": "book", "x": 0.75, "y": 0.4, "scale": 0.7}],
                    "connectors": [],
                })
                start = float(index * 2)
                for offset, token in enumerate(("Fact", "number", number_words[index] + ".")):
                    words.append({"word": token, "start": start + offset * 0.35,
                                  "end": start + offset * 0.35 + 0.3})
            plan_path = root / "scenes.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            words_path = root / "words.json"
            words_path.write_text(json.dumps(words), encoding="utf-8")
            audio_path = root / "voice.wav"
            sample_rate = 16000
            with wave.open(str(audio_path), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(sample_rate)
                frames = bytearray()
                for sample in range(sample_rate * 15):
                    value = int(5000 * math.sin(2 * math.pi * 440 * sample / sample_rate))
                    frames.extend(struct.pack("<h", value))
                audio.writeframes(frames)
            output = root / "final.mp4"
            quality_path = root / "quality.json"
            quality = pipeline.run_pipeline(str(script_path), str(plan_path), str(words_path),
                                            str(audio_path), str(output), str(quality_path))
            self.assertEqual(quality["verdict"], "pass", quality["reasons"])
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 10000)
            self.assertEqual(quality["technical"]["width"], 1080)
            self.assertEqual(quality["technical"]["height"], 1920)
            self.assertEqual(json.loads(quality_path.read_text(encoding="utf-8"))["verdict"], "pass")


if __name__ == "__main__":
    unittest.main()
