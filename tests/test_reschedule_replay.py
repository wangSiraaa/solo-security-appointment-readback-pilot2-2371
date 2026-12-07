"""重放附件的两次改时例（取自 known_issues/ 的旧提交缺陷）。

两个用例在旧提交上均失败，作为本分支首先重放的红色用例：

1. 同一原实例被第二次改时后，对外公布的占用必须跟随 *最后一次办妥* 的时间；
2. 改时同时换房后，匿名窗口里该时段必须出现在目标房间而不是原房间。

它们同时约束“供导入的匿名窗口对齐真正办妥的约期”。
"""

import unittest

from caldesk.ical import ICalendarReader
from caldesk.scenario import build_world
from caldesk.time_utils import as_utc, local


class RepeatRescheduleReplayTest(unittest.TestCase):
    def test_second_accepted_time_is_published(self):
        world = build_world()
        original = local(2026, 11, 18, 10, 0)
        first = local(2026, 11, 4, 16, 0)
        second = local(2026, 11, 5, 16, 0)

        def changed_slots():
            exported = ICalendarReader().parse(world.lender.export())[0]
            relevant = {as_utc(t).strftime("%Y%m%dT%H%M%SZ")
                        for t in (first, second)}
            starts = []
            for event in exported["_children"]:
                if event["_name"] != "VEVENT":
                    continue
                props = {key: value for key, _, value in event["_props"]}
                if (props.get("LOCATION") == "接待室B"
                        and props.get("DTSTART") in relevant):
                    starts.append(props["DTSTART"])
            return starts

        first_receipt = world.engine.reschedule_instance(
            "north-biweekly", original, first, None)
        self.assertEqual(first_receipt.new_start, first)
        self.assertEqual(changed_slots(), ["20261104T210000Z"])
        second_receipt = world.engine.reschedule_instance(
            "north-biweekly", original, second, None)
        self.assertEqual(second_receipt.new_start, second)
        # 重放例 1：匿名窗口必须对齐最后一次真正办妥的约期
        self.assertEqual(changed_slots(), ["20261105T210000Z"])


class RoomTransferReplayTest(unittest.TestCase):
    def test_public_calendar_names_the_room_that_was_booked(self):
        world = build_world()
        original = local(2026, 11, 18, 10, 0)
        target = local(2026, 11, 5, 16, 0)
        target_room = "接待室A"

        def rooms_at_target():
            exported = ICalendarReader().parse(world.lender.export())[0]
            rooms = []
            for event in exported["_children"]:
                if event["_name"] != "VEVENT":
                    continue
                props = {key: value for key, _, value in event["_props"]}
                if props.get("DTSTART") == "20261105T210000Z":
                    rooms.append(props["LOCATION"])
            return rooms

        self.assertEqual(rooms_at_target(), [])
        receipt = world.engine.reschedule_instance(
            "north-biweekly", original, target, target_room)
        self.assertEqual(receipt.action, "RESCHEDULE")
        self.assertEqual(receipt.new_start, target)
        # 重放例 2：办妥的换房必须进入匿名窗口
        self.assertEqual(rooms_at_target(), [target_room])


if __name__ == "__main__":
    unittest.main()
