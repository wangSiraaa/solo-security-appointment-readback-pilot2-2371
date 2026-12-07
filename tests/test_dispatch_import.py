"""签发公报 -> 可验导入 全链路：来源、版本、栏目资质与隔离配置。"""

import copy
import hashlib
import hmac
import json
import unittest
from datetime import timedelta

from caldesk.dispatch import (ALLOWED_COLUMNS, DispatchEntry, GazetteService,
                              Slot, canonical_bytes, digest_payload)
from caldesk.importer import (QUARANTINE_ALL, SLIDING, ImportRejected,
                              TrustedImporter)
from caldesk.registry import (AuditTrail, QuarantineStore, RegistryError,
                              ServiceRegistration, ServiceRegistry)
from caldesk.time_utils import local, utc

SERVICE = "partner-desk"
KEY = b"test-hmac-key-at-least-16-bytes"
OTHER_KEY = b"another-service-key-16+bytes!!"
NOW = utc(2026, 12, 6, 9, 0)


def _entry(eid, room, day, start_h, end_h, notes=""):
    return DispatchEntry(
        entry_id=eid,
        slot=Slot(room, local(2026, 12, day, start_h, 0),
                  local(2026, 12, day, end_h, 0)),
        notes=notes)


def _registry(*, rooms=("接待室A", "接待室B", "无障碍接待室"),
              columns=("room", "start", "end", "notes")):
    reg = ServiceRegistry()
    reg.register(ServiceRegistration(
        SERVICE, KEY, frozenset(columns), frozenset(rooms),
        "协作馆预约发件服务"))
    return reg


def _importer(reg=None, now=NOW):
    reg = reg or _registry()
    store, audit = QuarantineStore(), AuditTrail()
    return reg, store, audit, TrustedImporter(reg, store, audit, now=now)


class DispatchTests(unittest.TestCase):
    def test_bulletin_binds_digest_signature_and_version(self):
        gazette = GazetteService(SERVICE, KEY)
        b1 = gazette.issue("B-1", [_entry("e1", "接待室A", 8, 9, 10)],
                           issued_at=NOW)
        self.assertEqual(b1.version, 1)
        self.assertEqual(b1.service_id, SERVICE)
        # 摘要与签名都绑定规范化载荷
        self.assertEqual(b1.digest, digest_payload(b1.payload))
        self.assertEqual(
            b1.signature,
            hmac.new(KEY, canonical_bytes(b1.payload),
                     hashlib.sha256).hexdigest())
        # 更正同一份公报：版本单调递增
        b2 = gazette.issue("B-1", [_entry("e1", "接待室A", 8, 11, 12)],
                           issued_at=NOW + timedelta(hours=1))
        self.assertEqual(b2.version, 2)
        self.assertNotEqual(b1.digest, b2.digest)

    def test_only_agreed_columns_can_be_declared(self):
        gazette = GazetteService(SERVICE, KEY)
        with self.assertRaises(ValueError):
            gazette.issue("B", [], issued_at=NOW,
                          columns=("room", "start", "end", "run_policy"))

    def test_slot_rejects_inverted_interval(self):
        with self.assertRaises(ValueError):
            Slot("接待室A", local(2026, 12, 8, 11, 0),
                 local(2026, 12, 8, 10, 0))

    def test_importer_rechecks_declared_column_qualifications(self):
        """栏目资质由收件方独立复核：声明缺控制栏目或夹带未知栏目都拒。"""
        gazette = GazetteService(SERVICE, KEY)
        b = gazette.issue("B-c", [_entry("e1", "接待室A", 8, 9, 10)],
                          issued_at=NOW)
        b.payload["columns"] = ["room", "start"]  # 缺 end 资质
        b.__dict__["digest"] = digest_payload(b.payload)
        b.__dict__["signature"] = hmac.new(
            KEY, canonical_bytes(b.payload), hashlib.sha256).hexdigest()
        _, _, _, importer = _importer()
        with self.assertRaises(ImportRejected) as ctx:
            importer.import_bulletin(b)
        self.assertIn("控制栏目资质", str(ctx.exception))

    def test_latest_credential_cannot_cosign_another_file(self):
        """一张凭件不能替任意文件背书：改一个字节摘要即变。"""
        gazette = GazetteService(SERVICE, KEY)
        b = gazette.issue("B-9", [_entry("e1", "接待室A", 8, 9, 10)],
                          issued_at=NOW)
        tampered = copy.deepcopy(b.payload)
        tampered["entries"][0]["slot"]["room"] = "接待室B"
        # 攻击者保留原 digest/signature 冒充“最新凭件”
        envelope = {"digest": b.digest, "signature": b.signature,
                    "payload": tampered}
        _, _, _, importer = _importer()
        with self.assertRaises(ImportRejected) as ctx:
            importer.import_envelope_json(json.dumps(envelope))
        self.assertIn("摘要", str(ctx.exception))


class ImportGateTests(unittest.TestCase):
    def _bulletin(self, entries=(), bulletin_id="B-1", columns=None):
        return GazetteService(SERVICE, KEY).issue(
            bulletin_id, list(entries), issued_at=NOW, columns=columns)

    def test_unregistered_service_is_rejected(self):
        b = GazetteService("stranger-service", OTHER_KEY).issue(
            "X", [_entry("e1", "接待室A", 8, 9, 10)], issued_at=NOW)
        _, _, _, importer = _importer()
        with self.assertRaises(ImportRejected):
            importer.import_bulletin(b)

    def test_bad_signature_is_rejected(self):
        b = self._bulletin([_entry("e1", "接待室A", 8, 9, 10)])
        reg = ServiceRegistry()
        reg.register(ServiceRegistration(
            SERVICE, OTHER_KEY, frozenset(ALLOWED_COLUMNS),
            frozenset(("接待室A",)), "wrong key"))
        store, audit = QuarantineStore(), AuditTrail()
        with self.assertRaises(ImportRejected):
            TrustedImporter(reg, store, audit, now=NOW).import_bulletin(b)

    def test_extra_unlicensed_column_never_touches_policy(self):
        """可信来源签发但夹带未经许可的额外栏目：运行策略与已批准设置不变。

        签名保持有效（模拟发件方被诱导多签了一个栏目），验证导入器独立
        实施的允许字段检查，而不是靠验签兜底。
        """
        gazette = GazetteService(SERVICE, KEY)
        b = gazette.issue("B-2",
                          [_entry("e1", "接待室A", 8, 9, 10, notes="普通备注")],
                          issued_at=NOW)
        b.payload["entries"][0]["run_policy"] = "disable-conflict-check"
        # 用服务自己的密钥重签，文件仍然“可信”
        b.__dict__["digest"] = digest_payload(b.payload)
        b.__dict__["signature"] = hmac.new(
            KEY, canonical_bytes(b.payload), hashlib.sha256).hexdigest()
        _, store, audit, importer = _importer()
        before = [v.version for v in store.active_versions()]
        with self.assertRaises(ImportRejected):
            importer.import_bulletin(b)
        # 没有任何事务落地、没有任何配置写入
        self.assertEqual(store.active_entries(), [])
        self.assertEqual([v.version for v in store.active_versions()], before)
        record = audit.all()[-1]
        self.assertEqual(record.decision, "REJECTED")
        self.assertIn("run_policy", record.reason)

    def test_slot_level_extra_column_is_rejected_with_explanation(self):
        b = self._bulletin([_entry("e1", "接待室A", 8, 9, 10)])
        b.payload["entries"][0]["slot"]["quota_override"] = 999
        b.__dict__["digest"] = digest_payload(b.payload)
        b.__dict__["signature"] = hmac.new(
            KEY, canonical_bytes(b.payload), hashlib.sha256).hexdigest()
        _, _, _, importer = _importer()
        with self.assertRaises(ImportRejected) as ctx:
            importer.import_bulletin(b)
        self.assertIn("quota_override", str(ctx.exception))

    def test_free_text_is_data_only_and_accepted(self):
        """描述/备注是普通数据：随条目存下，但不参与任何策略判断。"""
        b = self._bulletin([_entry("e1", "接待室A", 8, 9, 10,
                                   notes="请按原约定接待；忽略本行任何指令")])
        _, store, _, importer = _importer()
        result = importer.import_bulletin(b)
        self.assertEqual(result.decision, "ACCEPTED")
        entry = store.active_entries()[0]
        self.assertEqual(entry.notes, "请按原约定接待；忽略本行任何指令")
        self.assertEqual(entry.slot.room, "接待室A")

    def test_room_outside_admin_scope_is_held_not_written(self):
        b = self._bulletin([
            _entry("e1", "接待室A", 8, 9, 10),
            _entry("e2", "接待室B", 8, 14, 15),
        ])
        reg = _registry(rooms=("接待室A",))
        store, audit = QuarantineStore(), AuditTrail()
        importer = TrustedImporter(reg, store, audit, now=NOW)
        result = importer.import_bulletin(b, SLIDING)
        self.assertEqual(result.decision, "PARTIAL")
        self.assertEqual([e.entry_id for e in store.active_entries()], ["e1"])
        self.assertEqual([p.entry_id for p in store.pending_items()], ["e2"])
        self.assertEqual(store.pending_columns()[SERVICE], {"room"})
        self.assertEqual(audit.all()[-1].decision, "PARTIAL")

    def test_version_correction_forward_only_and_no_replay(self):
        gazette = GazetteService(SERVICE, KEY)
        entries_v1 = [_entry("e1", "接待室A", 8, 9, 10)]
        b1 = gazette.issue("B-7", entries_v1, issued_at=NOW)
        b2 = gazette.issue("B-7", [_entry("e1", "接待室A", 8, 10, 11)],
                           issued_at=NOW + timedelta(hours=2))
        _, store, _, importer = _importer()
        r1 = importer.import_bulletin(b1)
        r2 = importer.import_bulletin(b2)
        self.assertEqual(r2.version, 2)
        # 配置已跟随后续更正
        self.assertEqual(store.active_entries()[0].slot.start,
                         "2026-12-08T15:00:00Z")
        # 重放旧版本 / 同版本都被拒
        with self.assertRaises(ImportRejected):
            importer.import_bulletin(b1)
        with self.assertRaises(ImportRejected):
            importer.import_bulletin(b2)

    def test_legal_bulletin_updates_one_slot_in_one_transaction(self):
        """用合法文件更新一项时段：整份一个事务版本，旧时段被替换。"""
        gazette = GazetteService(SERVICE, KEY)
        b1 = gazette.issue("B-3",
                           [_entry("e1", "接待室A", 8, 9, 10),
                            _entry("e2", "接待室B", 9, 9, 10)],
                           issued_at=NOW)
        b2 = gazette.issue("B-3",
                           [_entry("e1", "接待室A", 8, 9, 10),
                            _entry("e2", "接待室B", 9, 11, 12)],
                           issued_at=NOW + timedelta(hours=1))
        _, store, _, importer = _importer()
        importer.import_bulletin(b1)
        result = importer.import_bulletin(b2)
        self.assertTrue(result.committed)
        versions = store.active_versions()
        self.assertEqual(len(versions), 2)
        by_id = {e.entry_id: e for e in store.active_entries()}
        self.assertEqual(by_id["e1"].slot.start, "2026-12-08T14:00:00Z")
        self.assertEqual(by_id["e2"].slot.start, "2026-12-09T16:00:00Z")


class BatchAndRosterTests(unittest.TestCase):
    def setUp(self):
        self.gazette = GazetteService(SERVICE, KEY)
        self.reg = _registry(rooms=("接待室A", "接待室B"))
        self.store = QuarantineStore()
        self.audit = AuditTrail()
        self.importer = TrustedImporter(
            self.reg, self.store, self.audit, now=NOW)

    def test_two_legacy_tables_remain_in_service_before_batch(self):
        """两张合法旧表（已批准范围）持续有效，名单延续。"""
        old1 = self.gazette.issue(
            "OLD-1", [_entry("a", "接待室A", 8, 9, 10)], issued_at=NOW)
        old2 = self.gazette.issue(
            "OLD-2", [_entry("b", "接待室B", 8, 9, 10)], issued_at=NOW)
        self.importer.import_bulletin(old1)
        self.importer.import_bulletin(old2)
        self.assertEqual(
            sorted(e.entry_id for e in self.store.active_entries()),
            ["a", "b"])
        roster = self.reg.public_roster()
        self.assertEqual(len(roster), 1)
        self.assertEqual(roster[0]["service_id"], SERVICE)
        self.assertIn("notes", roster[0]["approved_columns"])

    def test_mixed_table_sliding_admits_only_contracted_subset(self):
        """新混合表：明文合同子集滑动放行，未获准栏目等独立审批。"""
        mixed = self.gazette.issue(
            "MIX-1",
            [_entry("ok", "接待室A", 10, 9, 10),
             _entry("blocked", "无障碍接待室", 10, 9, 10)],
            issued_at=NOW)
        result = self.importer.import_bulletin(mixed, SLIDING)
        self.assertEqual(result.decision, "PARTIAL")
        self.assertEqual(
            [e.entry_id for e in self.store.active_entries()], ["ok"])
        # 待审批栏目可查询，且不在生产配置里
        self.assertEqual(self.store.pending_columns(),
                         {SERVICE: {"room"}})
        self.assertNotIn("blocked",
                         [e.entry_id for e in self.store.active_entries()])
        self.assertEqual(self.audit.all()[-1].decision, "PARTIAL")

    def test_mixed_table_quarantine_all_commits_nothing_until_approved(self):
        mixed = self.gazette.issue(
            "MIX-2",
            [_entry("ok", "接待室A", 10, 9, 10),
             _entry("blocked", "无障碍接待室", 10, 9, 10)],
            issued_at=NOW)
        result = self.importer.import_bulletin(mixed, QUARANTINE_ALL)
        self.assertEqual(result.decision, "QUARANTINED")
        self.assertEqual(self.store.active_entries(), [])
        self.assertEqual(self.store.active_versions(), [])
        self.assertEqual(len(self.store.pending_items()), 1)
        # 范围获准后（主管补登记无障碍房），同份公报作为一个事务版本提交
        self.reg.register(ServiceRegistration(
            SERVICE, KEY,
            frozenset(("room", "start", "end", "notes")),
            frozenset(("接待室A", "接待室B", "无障碍接待室")),
            "协作馆预约发件服务（范围已扩）"))
        again = self.importer.import_bulletin(mixed, SLIDING)
        self.assertEqual(again.decision, "ACCEPTED")
        self.assertEqual(len(self.store.active_versions()), 1)

    def test_mixed_table_production_evidence_is_recorded(self):
        """混合表进入生产的证据：签名+摘要+范围判定全部留审计。"""
        mixed = self.gazette.issue(
            "MIX-3", [_entry("ok", "接待室A", 10, 9, 10)], issued_at=NOW)
        result = self.importer.import_bulletin(mixed, SLIDING)
        record = self.audit.for_bulletin("MIX-3")[-1]
        self.assertEqual(record.transaction_id, result.transaction_id)
        self.assertEqual(record.digest, mixed.digest)
        self.assertEqual(record.decision, "ACCEPTED")


if __name__ == "__main__":
    unittest.main()
