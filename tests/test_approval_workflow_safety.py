"""Regression checks for safeguards in the GitHub video-approval workflow."""
import pathlib
import re
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "approve-video.yml"


class ApprovalWorkflowSafetyTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_uploads_are_serialized_globally(self):
        # Different job IDs still update the same uploaded_hashes.json file.
        self.assertRegex(self.text, r"(?m)^  group: youtube-upload$")
        self.assertRegex(self.text, r"(?m)^  queue: max$")
        self.assertRegex(self.text, r"(?m)^  cancel-in-progress: false$")
        self.assertNotRegex(self.text, r"video-approval-\$\{\{\s*inputs\.job_id")

    def test_approval_record_is_validated_before_artifact_download(self):
        validate = self.text.index("name: Validate the exact pending approval")
        download = self.text.index("name: Download the exact job's retained video")
        self.assertLess(validate, download)
        self.assertIn("steps.validation.outcome == 'success'", self.text[download:])

    def test_approved_uploads_are_private_only(self):
        self.assertRegex(self.text, r"(?m)^      YOUTUBE_PRIVACY_STATUS: private$")
        uploader = (ROOT / "scripts" / "youtube_upload.py").read_text(encoding="utf-8")
        self.assertIn('if PRIVACY != "private":', uploader)
        self.assertIn('"privacyStatus": PRIVACY', uploader)
        self.assertIn('"privacy_status": PRIVACY', uploader)

    def test_youtube_upload_requires_persisted_approval_lock(self):
        self.assertIn("id: lock", self.text)
        self.assertIn("if: steps.lock.outcome == 'success'", self.text)
        self.assertIn("run: python3 scripts/youtube_upload.py", self.text)


if __name__ == "__main__":
    unittest.main()
