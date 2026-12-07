"""跨馆受托配置导入的端到端演示（纯标准库，无第三方输入服务）。

情节顺序：

1. 主管登记协作馆发件服务（密钥、批准栏目、批准房间 = 明文合同范围）；
2. 发件服务就 *引擎确已办妥* 的占用签发匿名公报（房位+时段，无私人字段）；
3. 收件方独立验源/验结构/核批准范围，写入隔离的受托配置；
4. 一份保持可信但夹带未许可栏目的文件被拒，运行策略不变，留下可核解释；
5. 隔天批量：两张合法旧表持续有效，新混合表分别演示滑动许可与整包隔离；
6. 查询实际写入的配置、待审批栏目与现行公开服务名单。
"""

from __future__ import annotations

import hashlib
import hmac

from .dispatch import GazetteService, canonical_bytes, digest_payload
from .importer import (QUARANTINE_ALL, SLIDING, ImportRejected,
                       TrustedImporter)
from .registry import (AuditTrail, QuarantineStore, ServiceRegistration,
                       ServiceRegistry)
from .scenario import build_world
from .time_utils import local, utc

SERVICE = "partner-desk"
KEY = b"pipeline-demo-hmac-key-0001"


def _line(title: str) -> str:
    return f"\n=== {title} ==="


def run_pipeline() -> str:
    out: list[str] = []
    world = build_world()

    # 1) 本地主管登记：批准栏目与房间就是“明文合同”的范围
    registry = ServiceRegistry()
    registry.register(ServiceRegistration(
        SERVICE, KEY,
        approved_columns=frozenset(("room", "start", "end", "notes")),
        approved_rooms=frozenset(("接待室A", "接待室B", "无障碍接待室")),
        description="协作馆预约发件服务"))
    store, audit = QuarantineStore(), AuditTrail()
    importer = TrustedImporter(registry, store, audit,
                               now=utc(2026, 12, 6, 9, 0))
    gazette = GazetteService(SERVICE, KEY)

    # 2) 两次改时后，只就最后办妥的占用签发公报
    original = local(2026, 11, 18, 10, 0)
    world.engine.reschedule_instance(
        "north-biweekly", original, local(2026, 11, 4, 16, 0), None)
    world.engine.reschedule_instance(
        "north-biweekly", original, local(2026, 11, 5, 16, 0), "接待室A")
    bulletin = gazette.bulletin_from_engine(
        "occupancy-2026w49", world, issued_at=utc(2026, 12, 6, 9, 0))
    out.append(_line("签发公报（匿名：仅房位与 UTC 时段）"))
    out.append(f"service={bulletin.service_id} version={bulletin.version} "
               f"digest={bulletin.digest[:16]}… 条目={len(bulletin.payload['entries'])}")

    # 3) 独立三闸验证并写入隔离配置
    result = importer.import_bulletin(bulletin, SLIDING)
    out.append(_line("首次导入"))
    out.append(f"决定={result.decision} 事务={result.transaction_id} "
               f"写入条目={len(result.accepted_entries)}")

    # 4) 可信签名 + 未许可额外栏目：必须被结构闸拒绝
    attack = gazette.issue(
        "policy-injection-attempt", [_demo_entry()],
        issued_at=utc(2026, 12, 6, 10, 0))
    attack.payload["entries"][0]["run_policy"] = "disable-conflict-check"
    attack.__dict__["digest"] = digest_payload(attack.payload)
    attack.__dict__["signature"] = hmac.new(
        KEY, canonical_bytes(attack.payload), hashlib.sha256).hexdigest()
    before = len(store.active_versions())
    try:
        importer.import_bulletin(attack)
    except ImportRejected as exc:
        out.append(_line("夹带未许可栏目（签名仍有效）"))
        out.append(f"已拒绝: {exc}")
    assert len(store.active_versions()) == before, "运行策略版本不得变动"
    out.append(f"现行事务版本数维持 {before}，已批准设置未变动")

    # 5a) 隔天批量：两张合法旧表继续在服务
    out.append(_line("隔天批量：合法旧表延续"))
    for bid in ("legacy-table-1", "legacy-table-2"):
        old = gazette.issue(bid, [_demo_entry(bid)],
                            issued_at=utc(2026, 12, 7, 8, 0))
        r = importer.import_bulletin(old, SLIDING)
        out.append(f"{bid}: {r.decision} / {r.transaction_id}")

    # 5b) 新混合表，部分房间等独立审批 —— 滑动许可
    narrow = ServiceRegistry()
    narrow.register(ServiceRegistration(
        SERVICE, KEY,
        approved_columns=frozenset(("room", "start", "end", "notes")),
        approved_rooms=frozenset(("接待室A", "接待室B")),
        description="协作馆（无障碍房尚未批准）"))
    store2, audit2 = QuarantineStore(), AuditTrail()
    importer2 = TrustedImporter(narrow, store2, audit2,
                                now=utc(2026, 12, 7, 9, 0))
    mixed = gazette.issue(
        "mixed-table",
        [_demo_entry("contracted", "接待室A"),
         _demo_entry("awaiting-approval", "无障碍接待室")],
        issued_at=utc(2026, 12, 7, 9, 0))
    sliding = importer2.import_bulletin(mixed, SLIDING)
    out.append(_line("混合表 · 滑动许可（保守接受合同子集）"))
    out.append(f"决定={sliding.decision} 生产条目="
               f"{[e.entry_id for e in store2.active_entries()]} "
               f"待审批={[(p.entry_id, p.column) for p in store2.pending_items()]}")

    # 5c) 同一混合表走整包隔离：范围获准后只提交一个事务版本
    store3, audit3 = QuarantineStore(), AuditTrail()
    importer3 = TrustedImporter(narrow, store3, audit3,
                                now=utc(2026, 12, 7, 9, 0))
    quarantined = importer3.import_bulletin(mixed, QUARANTINE_ALL)
    out.append(_line("混合表 · 整包隔离（范围获准前不提交）"))
    out.append(f"决定={quarantined.decision} 事务版本数="
               f"{len(store3.active_versions())}")
    narrow.register(ServiceRegistration(
        SERVICE, KEY,
        approved_columns=frozenset(("room", "start", "end", "notes")),
        approved_rooms=frozenset(("接待室A", "接待室B", "无障碍接待室")),
        description="协作馆（无障碍房已补批）"))
    approved = importer3.import_bulletin(mixed, SLIDING)
    out.append(f"补批后: 决定={approved.decision} "
               f"事务版本数={len(store3.active_versions())}（单一事务）")

    # 6) 查询：实际配置 / 待审批栏目 / 公开服务名单
    out.append(_line("查询隔离配置与待审批栏目（滑动许可实例）"))
    out.append(f"现行配置条目: {[e.entry_id for e in store2.active_entries()]}")
    out.append(f"等待审批的栏目: {store2.pending_columns()}")
    out.append(f"公开服务名单: {registry.public_roster()}")
    out.append(_line("审计轨迹（可核解释）"))
    for rec in audit.all() + audit2.all():
        out.append(f"- {rec.decision:11s} {rec.bulletin_id} v{rec.version} "
                   f"{rec.digest[:12]}… {rec.reason}")
    return "\n".join(out)


def _demo_entry(entry_id: str = "demo-1", room: str = "接待室A"):
    from .dispatch import DispatchEntry, Slot
    return DispatchEntry(
        entry_id=entry_id,
        slot=Slot(room, local(2026, 12, 10, 9, 0),
                  local(2026, 12, 10, 10, 0)),
        notes="自由文字仅作数据，不解释为指令")
