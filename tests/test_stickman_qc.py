"""Offline tests for the fail-closed Stickman media quality gate."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.stickman import qc


class StickmanQualityTests(unittest.TestCase):
    def test_valid_media_metadata_passes_only_when_all_contracts_match(self):
        probe = {"format": {"duration": "20.0"}, "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1080,
             "height": 1920, "avg_frame_rate": "30/1"},
            {"codec_type": "audio", "codec_name": "aac", "duration": "20.0"},
        ]}
        with patch.object(qc, "_probe", return_value=probe) as _p, patch.object(qc, "_black_frames", return_value=[]) as _b:
            result = qc.check_media("fake.mp4", expected_audio_duration=20.0)
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(result["technical"]["fps"], 30.0)
        self.assertEqual(result["reasons"], [])

    def test_wrong_dimensions_fail_closed(self):
        probe = {"format": {"duration": "20"}, "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 720,
             "height": 1280, "avg_frame_rate": "30/1"},
            {"codec_type": "audio", "codec_name": "aac", "duration": "20"},
        ]}
        with patch.object(qc, "_probe", return_value=probe), patch.object(qc, "_black_frames", return_value=[]):
            result = qc.check_media("fake.mp4", expected_audio_duration=20.0)
        self.assertEqual(result["verdict"], "fail")
        self.assertIn("video_dimensions_invalid", result["reasons"])

    def test_missing_audio_and_black_frames_fail(self):
        probe = {"format": {"duration": "20"}, "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1080,
             "height": 1920, "avg_frame_rate": "30/1"},
        ]}
        with patch.object(qc, "_probe", return_value=probe), patch.object(qc, "_black_frames", return_value=[{"duration": 1.0}]):
            result = qc.check_media("fake.mp4", expected_audio_duration=20.0)
        self.assertIn("audio_stream_missing", result["reasons"])
        self.assertIn("black_frames_detected", result["reasons"])

    def test_invalid_or_missing_probe_fails_closed(self):
        with patch.object(qc, "_probe", return_value=None):
            result = qc.check_media("missing.mp4", expected_audio_duration=20.0)
        self.assertEqual(result["verdict"], "fail")
        self.assertIn("ffprobe_failed", result["reasons"])

    def test_quality_report_is_written_with_fail_verdict_when_video_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "quality.json"
            result = qc.run_quality_gate(video_path=str(Path(folder) / "missing.mp4"),
                                         output_path=str(path))
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(result["verdict"], "fail")
        self.assertEqual(saved["verdict"], "fail")


if __name__ == "__main__":
    unittest.main()
