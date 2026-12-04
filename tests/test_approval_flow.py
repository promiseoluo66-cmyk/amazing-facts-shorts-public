import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import approval_process


class ApprovalFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.temp.name)
        self.old_root = approval_process.ROOT
        approval_process.ROOT = os.path.join(self.temp.name, "data", "youtube", "approvals")
        os.makedirs(approval_process.ROOT, exist_ok=True)
        self.job_id = "daily-123"
        self.run_id = "44923206305"
        self.state_file = os.path.join(approval_process.ROOT, self.job_id + ".json")
        self.write_state("pending")
        self.artifact = os.path.join(self.temp.name, "approved-artifact")
        os.makedirs(os.path.join(self.artifact, "video"), exist_ok=True)
        with open(os.path.join(self.artifact, "video", "final.mp4"), "wb") as handle:
            handle.write(b"fake-test-video")
        with open(os.path.join(self.artifact, "script.json"), "w", encoding="utf-8") as handle:
            json.dump({"title": "Test short"}, handle)
        with open(os.path.join(self.artifact, "quality.json"), "w", encoding="utf-8") as handle:
            json.dump({"verdict": "pass"}, handle)

    def tearDown(self):
        approval_process.ROOT = self.old_root
        os.chdir(self.old_cwd)
        self.temp.cleanup()

    def write_state(self, status):
        with open(self.state_file, "w", encoding="utf-8") as handle:
            json.dump({
                "job_id": self.job_id,
                "source_run_id": self.run_id,
                "status": status,
                "title": "Test short",
            }, handle)

    def read_state(self):
        with open(self.state_file, encoding="utf-8") as handle:
            return json.load(handle)

    def test_validate_accepts_only_the_exact_pending_record(self):
        approval_process.validate(Namespace(job_id=self.job_id, source_run_id=self.run_id))
        with self.assertRaises(ValueError):
            approval_process.validate(Namespace(job_id=self.job_id, source_run_id="wrong"))
        approval_process.reject(Namespace(job_id=self.job_id, source_run_id=self.run_id))
        with self.assertRaises(ValueError):
            approval_process.validate(Namespace(job_id=self.job_id, source_run_id=self.run_id))

    def test_validate_blocks_nonexistent_dry_run_job(self):
        with self.assertRaises(ValueError):
            approval_process.validate(Namespace(job_id="TEST-DRYRUN-0002", source_run_id="1"))

    def test_approve_moves_pending_to_uploading_and_duplicate_is_blocked(self):
        args = Namespace(job_id=self.job_id, source_run_id=self.run_id, artifact_dir=self.artifact)
        approval_process.begin(args)
        self.assertEqual(self.read_state()["status"], "uploading")
        with self.assertRaises(SystemExit) as raised:
            approval_process.begin(args)
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(self.read_state()["status"], "uploading")

    def test_reject_prevents_approval(self):
        approval_process.reject(Namespace(job_id=self.job_id, source_run_id=self.run_id))
        self.assertEqual(self.read_state()["status"], "rejected")
        with self.assertRaises(SystemExit):
            approval_process.begin(Namespace(job_id=self.job_id, source_run_id=self.run_id,
                                             artifact_dir=self.artifact))

    def test_wrong_source_run_cannot_change_state(self):
        with self.assertRaises(ValueError):
            approval_process.reject(Namespace(job_id=self.job_id, source_run_id="wrong"))
        self.assertEqual(self.read_state()["status"], "pending")

    def test_successful_upload_records_video_link(self):
        approval_process.begin(Namespace(job_id=self.job_id, source_run_id=self.run_id,
                                         artifact_dir=self.artifact))
        os.makedirs("output/youtube", exist_ok=True)
        with open("output/youtube/latest-upload.json", "w", encoding="utf-8") as handle:
            json.dump({"video_id": "abc123", "url": "https://www.youtube.com/watch?v=abc123",
                       "privacy_status": "private"}, handle)
        approval_process.finish(Namespace(job_id=self.job_id, source_run_id=self.run_id, result="success"))
        state = self.read_state()
        self.assertEqual(state["status"], "uploaded")
        self.assertEqual(state["youtube_video_id"], "abc123")
        self.assertEqual(state["privacy_status"], "private")


if __name__ == "__main__":
    unittest.main()
