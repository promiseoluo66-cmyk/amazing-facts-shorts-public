import os
import unittest
from unittest.mock import patch

from scripts.footage_policy import validate_footage_entries


class FootagePolicyTests(unittest.TestCase):
    def test_accepts_only_complete_visual_checker_approved_footage(self):
        entries = [
            {"found": True, "judge_status": "picked"},
            {"found": True, "judge_status": "picked"},
        ]
        self.assertTrue(validate_footage_entries(entries))

    def test_rejects_scene_without_matching_clip(self):
        entries = [
            {"found": True, "judge_status": "picked"},
            {"found": False, "judge_status": "none"},
        ]
        with self.assertRaisesRegex(ValueError, "scene 1 has no matching clip"):
            validate_footage_entries(entries)

    def test_rejects_unchecked_clip_even_if_old_bypass_flag_is_set(self):
        entries = [{"found": True, "judge_status": "skipped-temporary"}]
        with patch.dict(os.environ, {"SKIP_VISUAL_CHECK": "true", "SKIP_GROQ_CLIP_CHECK": "0"}):
            with self.assertRaisesRegex(ValueError, "was not approved by the visual checker"):
                validate_footage_entries(entries)

    def test_rejects_trial_status_without_explicit_trial_flag(self):
        entries = [{"found": True, "judge_status": "skipped_trial"}]
        with patch.dict(os.environ, {"SKIP_GROQ_CLIP_CHECK": "0"}):
            with self.assertRaisesRegex(ValueError, "was not approved by the visual checker"):
                validate_footage_entries(entries)

    def test_allows_tag_filtered_trial_status_only_with_explicit_trial_flag(self):
        entries = [{"found": True, "judge_status": "skipped_trial"}]
        with patch.dict(os.environ, {"SKIP_GROQ_CLIP_CHECK": "1"}):
            self.assertTrue(validate_footage_entries(entries))

    def test_rejects_empty_footage_list(self):
        with self.assertRaisesRegex(ValueError, "empty or invalid"):
            validate_footage_entries([])


if __name__ == "__main__":
    unittest.main()
