"""换房/重复改约与外借公报对齐的回归测试。

这些用例把 ``known_issues/room.py``、``known_issues/rebook.py`` 的复现
纳入 ``unittest discover``，并额外覆盖“第二次改房也必须替换第一次房间”。
"""

import unittest

from caldesk.ical import ICalendarReader, ICalendarWriter
from caldesk.model import InternalArchive
from caldesk.scenario import FIXED_DTSTAMP, build_world
from caldesk.time_utils import as_utc, local


class RoomAlignmentTests(unittest.TestCase):
    def _public_events(self, world):
        exported = world.lender.export()
        roots = ICalendarReader().parse(exported)
        events = []
        for event in ICalendarReader()._all_components(roots):
            if event["_name"] != "VEVENT":
                continue
            props = {key: value for key, _, value in event["_props"]}
            events.append(props)
        return events

    def test_confirmed_room_transfer_is_published_in_target_room(self):
        world = build_world()
        original = local(2026, 11, 18, 10, 0)
        target = local(2026, 11, 5, 16, 0)
        target_room = "接待室A"
        target_utc = as_utc(target).strftime("%Y%m%dT%H%M%SZ")

        before = [p["LOCATION"] for p in self._public_events(world)
                  if p.get("DTSTART") == target_utc]
        self.assertEqual(before, [])

        receipt = world.engine.reschedule_instance(
            "north-biweekly", original, target, target_room)
        self.assertEqual(receipt.action, "RESCHEDULE")
        self.assertEqual(receipt.new_room, target_room)

        after = [p["LOCATION"] for p in self._public_events(world)
                  if p.get("DTSTART") == target_utc]
        self.assertEqual(after, [target_room])

    def test_second_accepted_reschedule_replaces_previous_time_and_room(self):
        world = build_world()
        rid = local(2026, 11, 18, 10, 0)
        first = local(2026, 11, 4, 16, 0)
        second = local(2026, 11, 5, 16, 0)
        first_utc = as_utc(first).strftime("%Y%m%dT%H%M%SZ")
        second_utc = as_utc(second).strftime("%Y%m%dT%H%M%SZ")

        first_receipt = world.engine.reschedule_instance(
            "north-biweekly", rid, first, "接待室A")
        self.assertEqual(first_receipt.new_room, "接待室A")
        first_slots = [(p.get("DTSTART"), p.get("LOCATION"))
                       for p in self._public_events(world)
                       if p.get("DTSTART") in {first_utc, second_utc}]
        self.assertIn((first_utc, "接待室A"), first_slots)

        second_receipt = world.engine.reschedule_instance(
            "north-biweekly", rid, second, "接待室B")
        self.assertEqual(second_receipt.new_start, second)
        self.assertEqual(second_receipt.new_room, "接待室B")

        relevant = [(p.get("DTSTART"), p.get("LOCATION"))
                    for p in self._public_events(world)
                    if p.get("DTSTART") in {first_utc, second_utc}]
        self.assertEqual(relevant, [(second_utc, "接待室B")])

    def test_override_room_roundtrips_through_internal_icalendar(self):
        world = build_world()
        rid = local(2026, 11, 18, 10, 0)
        target = local(2026, 11, 5, 16, 0)
        world.engine.reschedule_instance(
            "north-biweekly", rid, target, "接待室A",
            moment=local(2026, 11, 1, 9, 0))

        ics = ICalendarWriter(dtstamp=FIXED_DTSTAMP).write_internal(
            world.north.series)
        self.assertIn(
            "RECURRENCE-ID;TZID=America/New_York:20261118T100000", ics)
        self.assertIn(
            "DTSTART;TZID=America/New_York:20261105T160000", ics)
        self.assertIn("LOCATION:接待室A", ics)

        reloaded = ICalendarReader().load_series(
            ics, world.rooms, owner="desk-north")
        series = reloaded[0]
        override = series.override_for(rid)
        self.assertEqual(override.room.name, "接待室A")

        archive = InternalArchive(firm="还原馆")
        archive.add_series(series)
        occupancy = [(room.name, start)
                     for room, start, _end, _s, _ov
                     in archive.all_occupancy()]
        self.assertIn(("接待室A", target), occupancy)
        self.assertNotIn(("接待室B", target), occupancy)


if __name__ == "__main__":
    unittest.main()
