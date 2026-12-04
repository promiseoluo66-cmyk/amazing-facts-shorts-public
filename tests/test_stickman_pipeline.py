"""Tests for the offline Stickman render + quality pipeline coordinator."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.stickman import pipeline, render


class StickmanPipelineTests(unittest.TestCase):
    def test_pipeline_validates_renders_then_runs_quality_gate(self):
        quality = {"verdict": "pass", "engine": "stickman_v2", "reasons": []}
        with patch.object(pipeline, "validate_scene_files", return_value={"verdict": "pass"}) as validate, \
             patch.object(pipeline, "render_video", return_value={"verdict": "rendered"}) as render_video, \
             patch.object(pipeline, "run_quality_gate", return_value=quality) as qc:
            result = pipeline.run_pipeline("script.json", "scenes.json", "words.json",
                                           "voice.mp3", "final.mp4", "quality.json")
        self.assertEqual(result["verdict"], "pass")
        validate.assert_called_once_with("scenes.json", "script.json")
        render_video.assert_called_once()
        qc.assert_called_once_with("final.mp4", "script.json", "scenes.json", "quality.json")

    def test_render_failure_writes_fail_report_and_skips_quality_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "quality.json"
            with patch.object(pipeline, "validate_scene_files", return_value={"verdict": "pass"}), \
                 patch.object(pipeline, "render_video", side_effect=render.RenderError("private detail")), \
                 patch.object(pipeline, "run_quality_gate") as qc:
                result = pipeline.run_pipeline("script.json", "scenes.json", "words.json",
                                               "voice.mp3", "final.mp4", str(report))
            saved_text = report.read_text(encoding="utf-8")
            saved = json.loads(saved_text)
        self.assertEqual(result["verdict"], "fail")
        self.assertIn("render_failed:RenderError", result["reasons"])
        self.assertEqual(saved["verdict"], "fail")
        self.assertNotIn("private detail", saved_text)
        qc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
