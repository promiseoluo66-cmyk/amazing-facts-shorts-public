"""Regression checks for failure-safe job result persistence."""
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "make-video.yml"


class MakeVideoWorkflowSafetyTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_optional_video_artifact_is_staged_only_when_present(self):
        self.assertIn("git add -A -- output/jobs output/footage data/youtube", self.text)
        self.assertIn(
            "          if [ -f output/video/final.mp4 ]; then\n"
            "            git add -A -- output/video/final.mp4\n"
            "          fi",
            self.text,
        )
        self.assertNotIn(
            "output/footage output/video/final.mp4",
            self.text,
        )

    def test_topics_file_is_staged_only_when_present(self):
        self.assertIn(
            "          if [ -f data/topics.json ]; then\n"
            "            git add -A -- data/topics.json\n"
            "          fi",
            self.text,
        )


if __name__ == "__main__":
    unittest.main()
