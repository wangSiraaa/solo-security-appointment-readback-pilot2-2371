"""收件方导入器：独立验源、独立结构检查、按本地批准范围写入隔离配置。

三道独立闸门（任何一道不过即拒，绝不因签名合法就跳过结构检查）：

1. **来源与完整性**：服务必须在本地主管名单内；HMAC 与 SHA-256 都按
   公报自带的规范化载荷重算，拒绝任何“拿一张最新凭件替别的文件背书”——
   摘要对不上就是别的文件，直接拒。
2. **结构与允许字段**：只接受登记过的 schema；条目只能含允许栏目，
   额外栏目（哪怕签了名）一律拒绝或隔离，绝不解释成运行指令；
   自由文字（notes）只当数据。
3. **本地批准范围与现行设置**：每条房位/时段都必须落在主管批准的
   房间名单与栏目范围内；版本必须新于已落地版本（更正可接受，回退拒绝）。

两种批量策略
============

* ``SLIDING``（滑动许可，默认）：只放行有明文合同（在批准范围内）的数据
  子集，未获准栏目/条目进待审批区，获准部分作为一个事务版本提交；
* ``QUARANTINE_ALL``：整包先进隔离，范围获准后才提交一个事务版本。
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import datetime

from .dispatch import (ALLOWED_COLUMNS, SCHEMA_VERSION, SLOT_COLUMNS,
                       Bulletin, canonical_bytes, digest_payload)
from .registry import (CONTROL_COLUMNS, NOTES_COLUMN, AuditRecord, AuditTrail,
                       PendingItem, QuarantineStore, ServiceRegistry,
                       StoredEntry, StoredSlot)

SLIDING = "SLIDING"
QUARANTINE_ALL = "QUARANTINE_ALL"


class ImportRejected(Exception):
    """结构、签名或批准范围不满足，整份拒绝。"""


@dataclass
class ImportResult:
    decision: str                      # ACCEPTED | PARTIAL | QUARANTINED | REJECTED
    transaction_id: str | None
    bulletin_id: str
    version: int
    digest: str
    accepted_entries: list[StoredEntry] = field(default_factory=list)
    pending: list[PendingItem] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def committed(self) -> bool:
        return self.transaction_id is not None


class TrustedImporter:
    def __init__(self, registry: ServiceRegistry, store: QuarantineStore,
                 audit: AuditTrail, *, now: datetime) -> None:
        self.registry = registry
        self.store = store
        self.audit = audit
        self.now = now

    # ------------------------------------------------------------------
    def import_bulletin(self, bulletin: Bulletin,
                        strategy: str = SLIDING) -> ImportResult:
        sid = bulletin.service_id
        bid = bulletin.bulletin_id
        ver = bulletin.version
        digest = bulletin.digest

        def reject(reason: str) -> ImportResult:
            self.audit.record(AuditRecord(
                None, sid, bid, ver, digest, "REJECTED", reason,
                recorded_at=self.now))
            raise ImportRejected(reason)

        # -- 闸门 1：来源登记 + 摘要/签名（验的是“这份字节”，不是别名）--
        if not self.registry.is_registered(sid):
            reject(f"来源服务 {sid} 未在主管批准名单登记")
        reg = self.registry.get(sid)
        actual_digest = digest_payload(bulletin.payload)
        if not hmac.compare_digest(actual_digest, digest):
            reject("公报摘要与载荷不符：凭件不能替另一份文件背书")
        expected_sig = hmac.new(reg.hmac_key, canonical_bytes(bulletin.payload),
                                hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_sig, bulletin.signature):
            reject("HMAC 验签失败：来源不可信或载荷被篡改")

        # -- 闸门 2：结构与允许字段（独立实施，不看签发方自我声明）-----
        payload = bulletin.payload
        if payload.get("schema") != SCHEMA_VERSION:
            reject(f"不支持的 schema: {payload.get('schema')!r}")
        if not isinstance(payload.get("entries"), list):
            reject("payload.entries 必须是列表")
        declared = set(payload.get("columns", ()))
        undeclared_schema = declared - ALLOWED_COLUMNS
        if undeclared_schema:
            reject(f"公报声明了未登记栏目: {sorted(undeclared_schema)}")
        # 三个控制栏目必须在声明名单内，缺栏目资质的公报不受理
        missing_declared = set(SLOT_COLUMNS) - declared
        if missing_declared:
            reject(f"公报缺少控制栏目资质: {sorted(missing_declared)}")
        structural = self._check_structure(payload)
        if structural:
            reject("；".join(structural))
        # -- 闸门 3：本地主管批准范围 + 现行版本设置 ---------------------
        version_problem = self._check_version(bid, ver)
        if version_problem:
            reject(version_problem)

        accepted, pending, scope_reasons = self._split_by_scope(
            reg, bulletin)

        # 整包隔离策略：任何未获准成分都不提交，整份待审批
        if strategy == QUARANTINE_ALL:
            for item in pending:
                self.store.hold_pending(item)
            reason = ("整包隔离：存在未获准栏目/房间，范围获批前不提交"
                      if pending else "整包隔离策略：等待统一放行")
            self.audit.record(AuditRecord(
                None, sid, bid, ver, digest, "QUARANTINED", reason,
                {"pending": len(pending)}, recorded_at=self.now))
            return ImportResult("QUARANTINED", None, bid, ver, digest,
                                pending=pending, reasons=[reason])
        if strategy != SLIDING:
            reject(f"未知导入策略: {strategy}")

        # 滑动许可：没有任何条目在合同范围内 -> 整份拒（不产生空事务）
        if not accepted:
            reason = "没有任何条目落在主管批准的明文合同范围内"
            self.audit.record(AuditRecord(
                None, sid, bid, ver, digest, "REJECTED", reason,
                {"pending": len(pending)}, recorded_at=self.now))
            raise ImportRejected(reason)

        for item in pending:
            self.store.hold_pending(item)
        tx = self.store.commit(sid, bid, ver, digest, accepted, self.now)
        decision = "PARTIAL" if pending else "ACCEPTED"
        reason = ("滑动许可：仅提交批准范围内子集，其余待独立审批"
                  if pending else "全部条目在批准范围内，整份提交")
        self.audit.record(AuditRecord(
            tx.transaction_id, sid, bid, ver, digest, decision, reason,
            {"accepted": len(accepted), "pending": len(pending),
             "scope_notes": scope_reasons}, recorded_at=self.now))
        return ImportResult(decision, tx.transaction_id, bid, ver, digest,
                            accepted_entries=accepted, pending=pending,
                            reasons=[reason, *scope_reasons])

    # ------------------------------------------------------------------
    def _check_structure(self, payload: dict) -> list[str]:
        """逐条目检查：只允许登记栏目；控制字段类型/形状必须合法。

        条目外壳固定为 ``entry_id / slot / notes``；其余任何键都是未许可
        栏目，哪怕公报签名合法也在此被独立拦下。
        """
        allowed_entry_keys = {"entry_id", "slot", NOTES_COLUMN}
        problems: list[str] = []
        seen_ids: set[str] = set()
        for idx, entry in enumerate(payload["entries"]):
            where = f"entries[{idx}]"
            if not isinstance(entry, dict):
                problems.append(f"{where} 不是对象")
                continue
            extra = set(entry) - allowed_entry_keys
            if extra:
                problems.append(f"{where} 含未许可额外栏目: {sorted(extra)}")
            entry_id = entry.get("entry_id")
            if not isinstance(entry_id, str) or not entry_id:
                problems.append(f"{where}.entry_id 缺失或非字符串")
            elif entry_id in seen_ids:
                problems.append(f"{where}.entry_id 重复: {entry_id}")
            else:
                seen_ids.add(entry_id)
            slot = entry.get("slot")
            if not isinstance(slot, dict):
                problems.append(f"{where}.slot 缺失或不是对象")
                continue
            slot_extra = set(slot) - set(SLOT_COLUMNS)
            if slot_extra:
                problems.append(
                    f"{where}.slot 含未许可额外栏目: {sorted(slot_extra)}")
            for col in SLOT_COLUMNS:
                if not isinstance(slot.get(col), str) or not slot.get(col):
                    problems.append(f"{where}.slot.{col} 缺失或非字符串")
            if all(isinstance(slot.get(c), str) for c in SLOT_COLUMNS):
                if not slot["start"].endswith("Z") or not slot["end"].endswith("Z"):
                    problems.append(f"{where}.slot 时间必须是 UTC（Z 结尾）")
                elif slot["end"] <= slot["start"]:
                    problems.append(f"{where}.slot 结束必须晚于开始")
            notes = entry.get(NOTES_COLUMN, "")
            if not isinstance(notes, str):
                problems.append(f"{where}.notes 必须是字符串（自由文字按数据处理）")
        return problems

    def _check_version(self, bulletin_id: str, version: int) -> str | None:
        for tx in self.store.active_versions():
            if tx.bulletin_id == bulletin_id:
                if version < tx.version:
                    return (f"公报 {bulletin_id} 版本回退：已落地 v{tx.version}，"
                            f"收到 v{version}，更正只能向前")
                if version == tx.version:
                    return f"公报 {bulletin_id} v{version} 已落地，重放不重复生效"
        return None

    def _split_by_scope(self, reg, bulletin: Bulletin):
        """按本地主管批准范围把条目分成 获准 / 待审批。"""
        accepted: list[StoredEntry] = []
        pending: list[PendingItem] = []
        reasons: list[str] = []
        for entry in bulletin.payload["entries"]:
            slot = entry["slot"]
            room = slot["room"]
            if not reg.room_in_scope(room):
                pending.append(PendingItem(
                    reg.service_id, bulletin.bulletin_id, bulletin.version,
                    entry["entry_id"], "room", room,
                    f"房间 {room} 不在主管批准名单 {sorted(reg.approved_rooms)}"))
                reasons.append(f"{entry['entry_id']}: 房间 {room} 待审批")
                continue
            # 控制栏目整体批准才允许写配置
            if not CONTROL_COLUMNS <= reg.approved_columns:
                pending.append(PendingItem(
                    reg.service_id, bulletin.bulletin_id, bulletin.version,
                    entry["entry_id"], "slot", slot,
                    "房位/时段控制栏目未完整批准"))
                reasons.append(f"{entry['entry_id']}: 控制栏目待审批")
                continue
            stored = StoredEntry(
                entry_id=entry["entry_id"],
                slot=StoredSlot(room=room, start=slot["start"],
                                end=slot["end"]),
                notes=entry.get(NOTES_COLUMN, ""))
            accepted.append(stored)
        return accepted, pending, reasons

    # ------------------------------------------------------------------
    def import_envelope_json(self, text: str,
                             strategy: str = SLIDING) -> ImportResult:
        """从传输信封 JSON 重建公报并导入（验签仍按载荷摘要）。"""
        envelope = json.loads(text)
        bulletin = Bulletin(payload=envelope["payload"],
                            digest=envelope["digest"],
                            signature=envelope["signature"])
        return self.import_bulletin(bulletin, strategy)
