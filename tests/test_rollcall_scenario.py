"""端到端清点封账演示与落盘核验材料测试。"""

import json
import tempfile
import unittest
from pathlib import Path

from caldesk.rollcall_scenario import format_rollcall_demo, run_rollcall_demo


class RollcallScenarioTests(unittest.TestCase):
    def test_demo_selects_zone_stage_seal_and_writes_private_free_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            demo = run_rollcall_demo(out)
            text = format_rollcall_demo(demo)

            self.assertIn("有限范围的阶段结论", text)
            self.assertFalse(demo.old_receipt.current_sealable)
            self.assertEqual(demo.old_receipt.status, "SUPERSEDED")
            self.assertTrue(demo.new_receipt.current_sealable)
            self.assertEqual(demo.new_receipt.zone_id, "接待室C")
            self.assertEqual(demo.new_receipt.present_count, 22)
            self.assertIsNotNone(demo.blocked_error)
            self.assertIn("SHARED-SESSION", demo.blocked_error)

            required = [
                "rollcall_verification_old_a.json",
                "rollcall_verification_new_c.json",
                "rollcall_liaison_current.json",
                "rollcall_history_old_a.json",
                "rollcall_blocked_full_coverage.json",
            ]
            for name in required:
                self.assertTrue((out / name).exists(), name)

            for path in out.glob("*.json"):
                raw = path.read_text(encoding="utf-8")
                payload = json.loads(raw)
                serialized = json.dumps(payload, ensure_ascii=False)
                self.assertNotIn("records", payload if isinstance(payload, dict) else [])
                self.assertNotIn("SIM-", serialized)
                self.assertNotIn("checked_in_at", serialized)

            current = json.loads((out / "rollcall_liaison_current.json").read_text())
            self.assertEqual([item["conclusion_id"] for item in current],
                             ["CONC-COMMUNITY-C"])
            self.assertEqual(current[0]["coverage_zones"], ["接待室C"])


if __name__ == "__main__":
    unittest.main()
