"""端到端：引擎办妥改约 -> 发件服务签发公报 -> 收件方验签导入隔离配置。

约束“供导入的匿名窗口对齐真正办妥的约期”：公报只从
``engine.room_busy`` 的真实占用生成，两次改时后导入侧看到的
时段必须等于最后一次办妥的结果。
"""

import unittest

from caldesk.dispatch import GazetteService
from caldesk.importer import SLIDING, TrustedImporter
from caldesk.registry import (AuditTrail, QuarantineStore,
                              ServiceRegistration)
from caldesk.scenario import build_world
from caldesk.time_utils import local, utc

SERVICE = "partner-desk"
KEY = b"end-to-end-hmac-key-1234567890"


def _importer(rooms):
    reg = ServiceRegistration(
        SERVICE, KEY,
        frozenset(("room", "start", "end", "notes")),
        frozenset(rooms), "协作馆预约发件服务")
    from caldesk.registry import ServiceRegistry
    registry = ServiceRegistry()
    registry.register(reg)
    store, audit = QuarantineStore(), AuditTrail()
    return registry, store, audit, TrustedImporter(
        registry, store, audit, now=utc(2026, 12, 6, 9, 0))


class EngineToImportTests(unittest.TestCase):
    def test_bulletin_tracks_last_accepted_reschedule_and_room(self):
        world = build_world()
        gazette = GazetteService(SERVICE, KEY)
        registry, store, audit, importer = _importer(world.rooms)

        original = local(2026, 11, 18, 10, 0)
        # 两次改时：第一次换时间，第二次换时间+换房，只有最后一次算办妥
        world.engine.reschedule_instance(
            "north-biweekly", original, local(2026, 11, 4, 16, 0), None)
        world.engine.reschedule_instance(
            "north-biweekly", original, local(2026, 11, 5, 16, 0), "接待室A")

        bulletin = gazette.bulletin_from_engine(
            "reschedule-bulletin", world, issued_at=utc(2026, 12, 6, 9, 0))
        # 公报不含任何私人字段，只有房间与 UTC 时段
        raw = str(bulletin.payload)
        for secret in ("当事人", "隔周面谈", "north-biweekly"):
            self.assertNotIn(secret, raw)

        result = importer.import_bulletin(bulletin, SLIDING)
        self.assertEqual(result.decision, "ACCEPTED")

        # 导入配置里：新时段落在目标房间接待室A，旧房间接待室B 没有该时段
        moved = [e for e in store.active_entries()
                 if e.slot.start == "2026-11-05T21:00:00Z"]
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0].slot.room, "接待室A")
        self.assertFalse(
            any(e.slot.start == "2026-11-04T21:00:00Z"
                for e in store.active_entries()),
            "第一次改时的旧约期不得残留在受托配置里")

        # 审计可核：来源、版本、摘要与决定齐全
        record = audit.for_bulletin("reschedule-bulletin")[-1]
        self.assertEqual(record.service_id, SERVICE)
        self.assertEqual(record.digest, bulletin.digest)
        self.assertEqual(record.decision, "ACCEPTED")

    def test_second_engine_bulletin_corrects_imported_slot(self):
        """后续更正公报把同一条约期改到新时段，导入配置原子跟进。"""
        world = build_world()
        gazette = GazetteService(SERVICE, KEY)
        _, store, _, importer = _importer(world.rooms)

        b1 = gazette.bulletin_from_engine(
            "B", world, issued_at=utc(2026, 12, 6, 9, 0))
        importer.import_bulletin(b1)
        before = len(store.active_entries())

        world.engine.reschedule_instance(
            "north-biweekly", local(2026, 11, 18, 10, 0),
            local(2026, 11, 6, 16, 0), None)
        b2 = gazette.bulletin_from_engine(
            "B", world, issued_at=utc(2026, 12, 7, 9, 0))
        self.assertEqual(b2.version, 2)
        result = importer.import_bulletin(b2)
        self.assertTrue(result.committed)
        # 条目数不变（占用集合大小相同），但新约期已进配置
        self.assertEqual(len(store.active_entries()), before)
        self.assertTrue(
            any(e.slot.start == "2026-11-06T21:00:00Z"
                for e in store.active_entries()))


if __name__ == "__main__":
    unittest.main()
