"""D2/D3 修复回归：合法换屋回单必须与真实对外房间/时间一致。

``known_issues/room.py`` 与 ``known_issues/rebook.py`` 是题面指定的核对
脚本；这里把同样的判定纳入 unittest discover，并额外覆盖证据审计器
对“人为不一致”的检出能力与换屋房间的 ICS 往返。
"""

import subprocess
import sys
import unittest
from pathlib import Path

from caldesk.evidence import audit_scope, audit_world
from caldesk.ical import ICalendarReader
from caldesk.model import Receipt, Override, Room, Series
from caldesk.scenario import build_world
from caldesk.time_utils import as_utc, local

ROOT = Path(__file__).resolve().parents[1]


def external_room_at(ics_text: str, utc_stamp: str) -> list[str]:
    reader = ICalendarReader()
    roots = reader.parse(ics_text)
    rooms = []
    for ev in reader._all_components(roots):
        if ev["_name"] != "VEVENT":
            continue
        props = {k: v for k, _p, v in ev["_props"]}
        if props.get("DTSTART") == utc_stamp:
            rooms.append(props["LOCATION"])
    return rooms


class RoomScopeFixTests(unittest.TestCase):
    def test_d3_target_room_from_legal_receipt_is_published(self):
        """room.py D3：回单确认换入接待室A，对外区段 LOCATION 必须是 A。"""
        world = build_world()
        original = local(2026, 11, 18, 10, 0)
        target = local(2026, 11, 5, 16, 0)
        receipt = world.engine.reschedule_instance(
            "north-biweekly", original, target, "接待室A")
        self.assertEqual(receipt.new_room, "接待室A")
        ics = world.lender.export()
        self.assertEqual(external_room_at(ics, "20261105T210000Z"),
                         ["接待室A"])
        audit = audit_world(world)
        self.assertTrue(audit.consistent,
                        msg="\n".join(c.detail for c in audit.mismatches))

    def test_d2_latest_accepted_time_wins_in_public_calendar(self):
        """rebook.py D2：同一原实例两次改约，对外只跟最新合法回单。"""
        world = build_world()
        original = local(2026, 11, 18, 10, 0)
        first = local(2026, 11, 4, 16, 0)
        second = local(2026, 11, 5, 16, 0)
        r1 = world.engine.reschedule_instance(
            "north-biweekly", original, first, None)
        r2 = world.engine.reschedule_instance(
            "north-biweekly", original, second, None)
        self.assertEqual(r1.new_start, first)
        self.assertEqual(r2.new_start, second)
        # 回单流水两条都在（审计证据 append-only）
        receipts = [r for r in world.north.receipts
                    if r.uid == "north-biweekly"]
        self.assertEqual([r.receipt_id for r in receipts],
                         [r1.receipt_id, r2.receipt_id])
        # 生效例外每实例只有一条，且锚定最新时间/房间
        series = world.north.get("north-biweekly")
        same_rid = [ov for ov in series.overrides
                    if ov.recurrence_id == original]
        self.assertEqual(len(same_rid), 1)
        self.assertEqual(same_rid[0].new_start, second)
        self.assertEqual(same_rid[0].room.name, "接待室B")  # 未指定换房→原房
        ics = world.lender.export()
        self.assertEqual(external_room_at(ics, "20261104T210000Z"), [])
        self.assertEqual(external_room_at(ics, "20261105T210000Z"),
                         ["接待室B"])
        self.assertTrue(audit_world(world).consistent)

    def test_cancel_supersedes_prior_reschedule_for_same_instance(self):
        world = build_world()
        rid = local(2026, 11, 18, 10, 0)
        world.engine.reschedule_instance(
            "north-biweekly", rid, local(2026, 11, 5, 16, 0), "接待室A")
        world.engine.cancel_instance("north-biweekly", rid)
        series = world.north.get("north-biweekly")
        ov = next(ov for ov in series.overrides if ov.recurrence_id == rid)
        self.assertTrue(ov.cancelled)
        # 取消后目标新时段不再占房，原实例也不占
        ics = world.lender.export()
        self.assertEqual(external_room_at(ics, "20261105T210000Z"), [])

    def test_audit_detects_external_room_mismatch(self):
        """审计器必须能抓出“回单说A、对外写B”的不一致（修复前的 D3）。"""
        receipt = Receipt(
            receipt_id="R-TEST-1", uid="u1",
            recurrence_id=local(2026, 11, 18, 10, 0), action="RESCHEDULE",
            actor="desk-north", guest="甲",
            old_start=local(2026, 11, 18, 10, 0),
            new_start=local(2026, 11, 5, 16, 0),
            new_room="接待室A")
        # 故意构造旧缺陷输出：目标时刻 LOCATION=接待室B
        bad_ics = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
            "BEGIN:VEVENT\r\nUID:x@c\r\n"
            "DTSTART:20261105T210000Z\r\nDTEND:20261105T220000Z\r\n"
            "SUMMARY:占用\r\nLOCATION:接待室B\r\nEND:VEVENT\r\n"
            "END:VCALENDAR\r\n")
        audit = audit_scope([receipt], bad_ics)
        self.assertFalse(audit.consistent)
        self.assertEqual(len(audit.mismatches), 1)
        self.assertEqual(audit.mismatches[0].expected_room, "接待室A")
        self.assertEqual(audit.mismatches[0].observed_room, "接待室B")

    def test_override_room_roundtrips_through_internal_ics(self):
        from caldesk.ical import ICalendarWriter
        rooms = {"接待室A": Room("接待室A"), "接待室B": Room("接待室B")}
        s = Series(
            uid="u-room", room=rooms["接待室B"], owner="desk-north",
            summary="换房往返", guest="甲",
            start=local(2026, 11, 18, 10, 0),
            end=local(2026, 11, 18, 11, 0),
            rrule={"FREQ": "WEEKLY", "COUNT": "1"},
            overrides=[Override(
                recurrence_id=local(2026, 11, 18, 10, 0),
                new_start=local(2026, 11, 5, 16, 0),
                room=rooms["接待室A"], sequence=1)])
        ics = ICalendarWriter(dtstamp=local(2026, 10, 1, 9, 0)).write_internal([s])
        self.assertIn("LOCATION:接待室A", ics)
        reloaded = ICalendarReader().load_series(ics, rooms, owner="desk-north")
        ov = reloaded[0].overrides[0]
        self.assertIsNotNone(ov.room)
        self.assertEqual(ov.room.name, "接待室A")
        self.assertEqual(as_utc(ov.new_start).strftime("%Y%m%dT%H%M%SZ"),
                         "20261105T210000Z")

    def test_known_issue_scripts_pass_as_subprocesses(self):
        for script in ("known_issues/room.py", "known_issues/rebook.py"):
            proc = subprocess.run(
                [sys.executable, str(ROOT / script)],
                cwd=str(ROOT), capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0,
                             msg=f"{script} failed:\n{proc.stdout}\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
