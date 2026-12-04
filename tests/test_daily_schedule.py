import re
import unittest
from pathlib import Path


class DailyScheduleTests(unittest.TestCase):
    def test_three_daily_slots_match_nigeria_delivery_targets(self):
        workflow = Path(".github/workflows/daily.yml").read_text(encoding="utf-8")
        cron_entries = re.findall(r"^\s+- cron: '([^']+)'$", workflow, re.MULTILINE)

        self.assertEqual(
            cron_entries,
            ["0 8 * * *", "0 14 * * *", "0 19 * * *"],
        )
        self.assertIn("09:00, 15:00 and 20:00", workflow)
        self.assertIn("WAT", workflow)


if __name__ == "__main__":
    unittest.main()
