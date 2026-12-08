"""把 known_issues/ 下的两份原提交复现脚本纳入 unittest 验收。

题面要求“用挂在原提交的工作树执行 rebook.py”确认缺陷、修复后该脚本必须
通过；room.py 是 D3 房间转移的同类复现。这里以子进程原样执行，避免
测试进程内的状态互相污染。
"""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ISSUES = ROOT / "known_issues"


class KnownIssueReproTests(unittest.TestCase):
    def _run(self, script: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ISSUES / script)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60)

    def test_rebook_second_reschedule_script_passes(self):
        proc = self._run("rebook.py")
        self.assertEqual(proc.returncode, 0,
                         msg=f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("OK", proc.stderr + proc.stdout)

    def test_room_transfer_script_passes(self):
        proc = self._run("room.py")
        self.assertEqual(proc.returncode, 0,
                         msg=f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("OK", proc.stderr + proc.stdout)


if __name__ == "__main__":
    unittest.main()
