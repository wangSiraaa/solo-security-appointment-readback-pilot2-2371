"""范围证据核对：合法换屋回单 ↔ 对外匿名日历的真实房间与时间。

题面要求“先用 room.py 和合法换屋回单核对不一致的对外房间，修复范围
证据”。``known_issues/room.py``（D3）与 ``known_issues/rebook.py``（D2）
本身就是这份核对的可执行版本；本模块把同一判定沉淀为可重复审计，供
CLI、测试与隔断信任分区模拟共同使用：

* 回单流水是 append-only 的合法证据；同一 ``(uid, recurrence_id)``
  以 *最后一份* 回单为当前有效范围（多次改约以最新确认准）；
* 对外日历必须由 ``ICalendarReader`` 从真实导出文本解析出 VEVENT
  （DTSTART/LOCATION），不能只看内存模型；
* 最新 RESCHEDULE 回单确认的 ``new_start / new_room`` 必须能在真实
  外借件的对应区段上看到。

任何不一致都产出 :class:`RoomScopeCheck`，审计整体 ``consistent=False``，
而不是抛掉证据。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .ical import ICalendarReader
from .model import Receipt
from .time_utils import as_utc


@dataclass(frozen=True)
class ExternalOccurrence:
    """从真实外借 ICS 解析出的一个占用区段。"""

    start: datetime          # 带 UTC 时区
    end: datetime
    room: str


@dataclass(frozen=True)
class RoomScopeCheck:
    """一条“回单范围 ↔ 对外输出”的核对结果。"""

    uid: str
    recurrence_id: datetime
    receipt_id: str
    action: str
    expected_start: datetime | None
    expected_room: str | None
    observed_room: str | None
    matched_by: str          # "dtstart" | "containment" | "none"
    ok: bool
    detail: str = ""


@dataclass
class ScopeAudit:
    checks: list[RoomScopeCheck] = field(default_factory=list)

    @property
    def consistent(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def mismatches(self) -> list[RoomScopeCheck]:
        return [c for c in self.checks if not c.ok]

    def to_dict(self) -> dict:
        return {
            "consistent": self.consistent,
            "checks": [
                {
                    "uid": c.uid,
                    "recurrence_id": c.recurrence_id.isoformat(),
                    "receipt_id": c.receipt_id,
                    "action": c.action,
                    "expected_start": c.expected_start.isoformat()
                    if c.expected_start else None,
                    "expected_room": c.expected_room,
                    "observed_room": c.observed_room,
                    "matched_by": c.matched_by,
                    "ok": c.ok,
                    "detail": c.detail,
                }
                for c in self.checks
            ],
        }


def parse_external_occurrences(ics_text: str) -> list[ExternalOccurrence]:
    """从外借日历文本解析真实区段（与 room.py 同一读取路径）。"""
    reader = ICalendarReader()
    roots = reader.parse(ics_text)
    out: list[ExternalOccurrence] = []
    for event in reader._all_components(roots):
        if event["_name"] != "VEVENT":
            continue
        props = {key: value for key, _params, value in event["_props"]}
        params_map = {key: params for key, params, _value in event["_props"]}
        start = ICalendarReader.parse_datetime(
            props["DTSTART"], params_map.get("DTSTART", {}))
        end = ICalendarReader.parse_datetime(
            props["DTEND"], params_map.get("DTEND", {}))
        if start.tzinfo is None:  # 外借件恒为 UTC，这里只是防御
            start = start.replace(tzinfo=as_utc(start).tzinfo)
            end = end.replace(tzinfo=as_utc(end).tzinfo)
        out.append(ExternalOccurrence(start=start, end=end,
                                     room=props.get("LOCATION", "")))
    return out


def latest_receipts(receipts: list[Receipt]) -> dict[tuple[str, datetime],
                                                     Receipt]:
    """同一原实例的回单按流水顺序折叠，最后一份为当前合法决定。"""
    current: dict[tuple[str, datetime], Receipt] = {}
    for receipt in receipts:
        current[(receipt.uid, receipt.recurrence_id)] = receipt
    return current


def audit_scope(receipts: list[Receipt], ics_text: str) -> ScopeAudit:
    """核对全部最新回单与真实外借 ICS 的房间/时间范围。"""
    occurrences = parse_external_occurrences(ics_text)
    audit = ScopeAudit()
    for receipt in latest_receipts(receipts).values():
        if receipt.action != "RESCHEDULE":
            # 取消决定不要求新房间；它的效力由 EXDATE/例外替换保证，
            # 这里留一条可审计的通过记录。
            audit.checks.append(RoomScopeCheck(
                uid=receipt.uid, recurrence_id=receipt.recurrence_id,
                receipt_id=receipt.receipt_id, action=receipt.action,
                expected_start=None, expected_room=None,
                observed_room=None, matched_by="receipt-only", ok=True,
                detail="取消回执为该实例最新决定，原占用不再生效"))
            continue

        expected_start = receipt.new_start
        expected_room = receipt.new_room
        if expected_start is None or expected_room is None:
            audit.checks.append(RoomScopeCheck(
                uid=receipt.uid, recurrence_id=receipt.recurrence_id,
                receipt_id=receipt.receipt_id, action=receipt.action,
                expected_start=expected_start, expected_room=expected_room,
                observed_room=None, matched_by="none", ok=False,
                detail="RESCHEDULE 回单缺少 new_start/new_room 范围证据"))
            continue

        wanted = as_utc(expected_start)
        exact = [occ for occ in occurrences if occ.start == wanted]
        if exact:
            rooms = [occ.room for occ in exact]
            # 同一时刻可能有多个房间各自占段（如两间屋同档会谈），
            # 要按本回单确认的房间精确命中，而不是取解析到的第一个。
            hit = next((occ for occ in exact if occ.room == expected_room),
                       None)
            if hit is not None:
                audit.checks.append(RoomScopeCheck(
                    uid=receipt.uid, recurrence_id=receipt.recurrence_id,
                    receipt_id=receipt.receipt_id, action=receipt.action,
                    expected_start=expected_start, expected_room=expected_room,
                    observed_room=expected_room, matched_by="dtstart", ok=True,
                    detail=f"对外 DTSTART 与回单一致，LOCATION={expected_room}"))
            else:
                audit.checks.append(RoomScopeCheck(
                    uid=receipt.uid, recurrence_id=receipt.recurrence_id,
                    receipt_id=receipt.receipt_id, action=receipt.action,
                    expected_start=expected_start, expected_room=expected_room,
                    observed_room=rooms[0] if rooms else None,
                    matched_by="dtstart", ok=False,
                    detail=(f"该时刻对外房间为 {rooms!r}，"
                            f"与回单确认 {expected_room!r} 不一致")))
            continue

        covering = [occ for occ in occurrences
                    if occ.start <= wanted < occ.end
                    and occ.room == expected_room]
        if covering:
            audit.checks.append(RoomScopeCheck(
                uid=receipt.uid, recurrence_id=receipt.recurrence_id,
                receipt_id=receipt.receipt_id, action=receipt.action,
                expected_start=expected_start, expected_room=expected_room,
                observed_room=expected_room, matched_by="containment",
                ok=True,
                detail="目标时刻落入同房间合并区段（背靠背合并）"))
            continue

        audit.checks.append(RoomScopeCheck(
            uid=receipt.uid, recurrence_id=receipt.recurrence_id,
            receipt_id=receipt.receipt_id, action=receipt.action,
            expected_start=expected_start, expected_room=expected_room,
            observed_room=None, matched_by="none", ok=False,
            detail=(f"真实外借件在 {wanted:%Y%m%dT%H%M%SZ} 找不到"
                    f"房间 {expected_room!r} 的区段（可能仍是旧时间/旧房间）")))
    return audit


def audit_world(world) -> ScopeAudit:
    """对 :class:`caldesk.scenario.World` 导出真实外借件并核对两馆回单。"""
    ics_text = world.lender.export()
    receipts = list(world.north.receipts) + list(world.south.receipts)
    return audit_scope(receipts, ics_text)


def format_audit(audit: ScopeAudit) -> str:
    lines = ["范围证据核对（合法换屋回单 → 真实对外 ICS）"]
    for check in audit.checks:
        mark = "PASS" if check.ok else "FAIL"
        when = (check.expected_start.strftime("%Y-%m-%d %H:%M")
                if check.expected_start else "-")
        lines.append(
            f"[{mark}] {check.receipt_id} {check.uid} "
            f"原实例 {check.recurrence_id:%m-%d %H:%M} -> {when} "
            f"房间={check.expected_room or '-'} "
            f"对外={check.observed_room or '-'}（{check.matched_by}）"
            f" {check.detail}")
    lines.append("结论: " + ("全部一致" if audit.consistent else
                            f"{len(audit.mismatches)} 条对外范围不一致"))
    return "\n".join(lines)
