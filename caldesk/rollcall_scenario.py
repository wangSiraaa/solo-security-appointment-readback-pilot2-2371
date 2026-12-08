"""题面“改约接待室匿名消防清点封账”的端到端演示。

全部人员均为模拟 token，输出只含区域、阶段和聚合计数。演示选择的路线是
**有限范围阶段结论**：A 区旧结论因房位 A→C 已生效而被标记替代；C 区重新
复点后形成当前可验证封账；不相容的多区全区声明会被阻止。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .rollcall import (
    AuthorityGrant,
    AuthorityRegistry,
    CheckInRecord,
    CompatibilityError,
    ExternalCountPortal,
    Placement,
    PlacementManifest,
    PublicCountView,
    PublicVerificationEntry,
    RecontactGate,
    RecountMaterial,
    RollCallLedger,
    Role,
    SealService,
    VerificationReceipt,
    canonical_json,
)
from .time_utils import local

T_MESSAGE = local(2026, 12, 7, 9, 5)
T_A_PREPARED = local(2026, 12, 7, 11, 10)
T_A_SIGNED = local(2026, 12, 7, 11, 20)
T_A_PUBLISHED = local(2026, 12, 7, 11, 30)
T_MOVE_OBSERVED = local(2026, 12, 8, 9, 0)
T_SYNC = local(2026, 12, 8, 11, 0)
T_C_PREPARED = local(2026, 12, 8, 11, 10)
T_C_SIGNED = local(2026, 12, 8, 11, 20)
T_C_PUBLISHED = local(2026, 12, 8, 11, 30)
T_QUERY = local(2026, 12, 8, 12, 0)


def _grant(grant_id: str, principal: str, role: Role, zones: tuple[str, ...]):
    return AuthorityGrant(
        grant_id=grant_id, principal_id=principal, role=role, zone_ids=zones,
        valid_from=local(2026, 12, 1, 0, 0),
        valid_until=local(2026, 12, 31, 23, 59))


def _ledger_material(*, round_id: str, stage_id: str, zone_id: str,
                     placement_digest: str, material_id: str,
                     expected: int, recounted_at) -> RecountMaterial:
    records = [
        CheckInRecord(
            token=f"SIM-{zone_id}-{index + 1:03d}", zone_id=zone_id,
            stage_id=stage_id,
            checked_in_at=local(2026, 12, 7, 9, 50)
            if zone_id == "接待室A" else local(2026, 12, 8, 9, 50),
        )
        for index in range(expected)
    ]
    ledger = RollCallLedger(round_id, stage_id, zone_id, records)
    return ledger.build_material(
        material_id=material_id, placement_digest=placement_digest,
        expected_count=expected, recounted_at=recounted_at,
        collector_id="lead-zhou")


@dataclass
class RollcallDemo:
    service: SealService
    gate_result: str
    old_receipt: VerificationReceipt
    new_receipt: VerificationReceipt
    current_views: list[PublicCountView]
    history_view: PublicCountView
    blocked_conflicts: tuple[str, ...]
    blocked_error: str | None
    output_files: dict[str, str]


def build_rollcall_demo() -> RollcallDemo:
    registry = AuthorityRegistry([
        _grant("G-LEAD", "lead-zhou", Role.LEAD,
               ("接待室A", "接待室B", "接待室C")),
        _grant("G-PUBLISHER", "pub-lin", Role.PUBLISHER,
               ("接待室A", "接待室B", "接待室C")),
        _grant("G-AUDITOR", "auditor-he", Role.AUDITOR,
               ("接待室A", "接待室B", "接待室C")),
        _grant("G-LIAISON", "liaison-wai", Role.LIAISON,
               ("接待室A", "接待室C")),
    ])
    service = SealService(registry)
    portal = ExternalCountPortal(service)
    verifier = PublicVerificationEntry(service)
    gate = RecontactGate()

    # 晚到换房消息只允许一次重新联系；联系结果与引擎已确认的新房位对齐。
    gate_result = gate.request_once(
        "MSG-ROOM-MOVE-001", T_MESSAGE,
        lambda: "负责人确认：SESSION-001 已从接待室B迁入接待室A，按A区点名")

    round_id = "DRILL-COMMUNITY-20261207"
    stage_id = "STAGE-AM"

    # 1) A 区有限范围阶段结论（基于确已迁入 A 的房位版本）。
    manifest_a = PlacementManifest.create(
        round_id, stage_id,
        [Placement("SESSION-001", "接待室A",
                   local(2026, 12, 7, 10, 0), local(2026, 12, 7, 11, 0))],
        T_MESSAGE)
    service.register_manifest(manifest_a)
    scope_a = service.create_scope(
        round_id=round_id, stage_id=stage_id, zone_id="接待室A",
        responsible_id="lead-zhou", created_at=T_A_PREPARED,
        manifest=manifest_a, scope_id="SCOPE-COMMUNITY-A-v1")
    material_a = _ledger_material(
        round_id=round_id, stage_id=stage_id, zone_id="接待室A",
        placement_digest=scope_a.placement_digest,
        material_id="MAT-COMMUNITY-A-001", expected=24,
        recounted_at=local(2026, 12, 7, 11, 5))
    service.seal_stage_conclusion(
        conclusion_id="CONC-COMMUNITY-A", scope=scope_a,
        material=material_a, prepared_by="lead-zhou",
        prepared_at=T_A_PREPARED, signer_id="lead-zhou",
        signed_at=T_A_SIGNED, publisher_id="pub-lin",
        published_at=T_A_PUBLISHED)

    # 2) 同一稳定场次又发生“已生效的新房位” A -> C；旧 A 结论必须复点。
    manifest_c = PlacementManifest.create(
        round_id, stage_id,
        [Placement("SESSION-001", "接待室C",
                   local(2026, 12, 8, 10, 0), local(2026, 12, 8, 11, 0))],
        T_MOVE_OBSERVED)
    service.synchronize_placements(manifest_c, T_SYNC)
    scope_c = service.create_scope(
        round_id=round_id, stage_id=stage_id, zone_id="接待室C",
        responsible_id="lead-zhou", created_at=T_C_PREPARED,
        manifest=manifest_c, scope_id="SCOPE-COMMUNITY-C-v1")
    material_c = _ledger_material(
        round_id=round_id, stage_id=stage_id, zone_id="接待室C",
        placement_digest=scope_c.placement_digest,
        material_id="MAT-COMMUNITY-C-001", expected=22,
        recounted_at=local(2026, 12, 8, 11, 5))
    service.seal_stage_conclusion(
        conclusion_id="CONC-COMMUNITY-C", scope=scope_c,
        material=material_c, prepared_by="lead-zhou",
        prepared_at=T_C_PREPARED, signer_id="lead-zhou",
        signed_at=T_C_SIGNED, publisher_id="pub-lin",
        published_at=T_C_PUBLISHED)

    old_receipt = verifier.verify("CONC-COMMUNITY-A", at=T_QUERY)
    new_receipt = verifier.verify("CONC-COMMUNITY-C", at=T_QUERY)
    current_views = portal.list_conclusions("liaison-wai", at=T_QUERY)
    history_view = portal.get_history_version(
        "liaison-wai", "CONC-COMMUNITY-A", 1, at=T_QUERY)

    # 3) 另造一组不相容区域结论：同一场次被 A/B 同时覆盖且缺 C，
    #    集中复核必须拒绝全区声明，而 A/B 单区结果仍可验证。
    conflict_a = PlacementManifest.create(
        "DRILL-INCOMPATIBLE", "STAGE-X",
        [Placement("SHARED-SESSION", "接待室A",
                   local(2026, 12, 9, 10, 0), local(2026, 12, 9, 11, 0))],
        T_A_PREPARED)
    conflict_b = PlacementManifest.create(
        "DRILL-INCOMPATIBLE", "STAGE-X",
        [Placement("SHARED-SESSION", "接待室B",
                   local(2026, 12, 9, 11, 0), local(2026, 12, 9, 12, 0))],
        T_A_PREPARED)
    scope_conflict_a = service.create_scope(
        round_id="DRILL-INCOMPATIBLE", stage_id="STAGE-X", zone_id="接待室A",
        responsible_id="lead-zhou", created_at=T_A_PREPARED,
        manifest=conflict_a, scope_id="SCOPE-CONFLICT-A")
    scope_conflict_b = service.create_scope(
        round_id="DRILL-INCOMPATIBLE", stage_id="STAGE-X", zone_id="接待室B",
        responsible_id="lead-zhou", created_at=T_A_PREPARED,
        manifest=conflict_b, scope_id="SCOPE-CONFLICT-B")
    material_conflict_a = _ledger_material(
        round_id="DRILL-INCOMPATIBLE", stage_id="STAGE-X", zone_id="接待室A",
        placement_digest=scope_conflict_a.placement_digest,
        material_id="MAT-CONFLICT-A", expected=10,
        recounted_at=T_A_SIGNED)
    material_conflict_b = _ledger_material(
        round_id="DRILL-INCOMPATIBLE", stage_id="STAGE-X", zone_id="接待室B",
        placement_digest=scope_conflict_b.placement_digest,
        material_id="MAT-CONFLICT-B", expected=12,
        recounted_at=T_A_SIGNED)
    service.seal_stage_conclusion(
        conclusion_id="CONC-CONFLICT-A", scope=scope_conflict_a,
        material=material_conflict_a, prepared_by="lead-zhou",
        prepared_at=T_A_PREPARED, signer_id="lead-zhou",
        signed_at=T_A_SIGNED, publisher_id="pub-lin",
        published_at=T_A_PUBLISHED)
    service.seal_stage_conclusion(
        conclusion_id="CONC-CONFLICT-B", scope=scope_conflict_b,
        material=material_conflict_b, prepared_by="lead-zhou",
        prepared_at=T_A_PREPARED, signer_id="lead-zhou",
        signed_at=T_A_SIGNED, publisher_id="pub-lin",
        published_at=T_A_PUBLISHED)

    report = service.compatibility_report(
        "DRILL-INCOMPATIBLE", "STAGE-X",
        required_zones=("接待室A", "接待室B", "接待室C"))
    blocked_error = None
    try:
        service.issue_full_coverage(
            declaration_id="FULL-COVERAGE-BLOCKED",
            round_id="DRILL-INCOMPATIBLE", stage_id="STAGE-X",
            reviewer_id="auditor-he", reviewed_at=T_QUERY,
            required_zones=("接待室A", "接待室B", "接待室C"))
    except CompatibilityError as exc:
        blocked_error = str(exc)

    return RollcallDemo(
        service=service, gate_result=gate_result,
        old_receipt=old_receipt, new_receipt=new_receipt,
        current_views=current_views, history_view=history_view,
        blocked_conflicts=report.conflicts, blocked_error=blocked_error,
        output_files={})


def run_rollcall_demo(out_dir: str | Path | None = None) -> RollcallDemo:
    demo = build_rollcall_demo()
    if out_dir is None:
        return demo
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    verifier = PublicVerificationEntry(demo.service)
    files = {
        "rollcall_verification_old_a.json":
            verifier.export_manifest("CONC-COMMUNITY-A"),
        "rollcall_verification_new_c.json":
            verifier.export_manifest("CONC-COMMUNITY-C"),
        "rollcall_liaison_current.json":
            [view.to_dict() for view in demo.current_views],
        "rollcall_history_old_a.json": demo.history_view.to_dict(),
        "rollcall_blocked_full_coverage.json": {
            "ok": False,
            "conflicts": list(demo.blocked_conflicts),
            "blocked_error": demo.blocked_error,
        },
    }
    for filename, payload in files.items():
        (directory / filename).write_text(
            canonical_json(payload) + "\n", encoding="utf-8")
    demo.output_files = {name: str(directory / name) for name in files}
    return demo


def format_rollcall_demo(demo: RollcallDemo) -> str:
    lines = [
        "清点封账路线：有限范围的阶段结论（按区域独立签发/核验）",
        f"晚到换房唯一重新联系：{demo.gate_result}",
        f"旧 A 区结论：status={demo.old_receipt.status}，"
        f"signature_valid={demo.old_receipt.signature_valid}，"
        f"current_sealable={demo.old_receipt.current_sealable}；"
        "旧版可授权回查，但不能替代新房位复点",
        f"新 C 区结论：status={demo.new_receipt.status}，"
        f"覆盖={','.join(demo.new_receipt.coverage_zones)}，"
        f"计数={demo.new_receipt.present_count}/"
        f"{demo.new_receipt.expected_count}，"
        f"current_sealable={demo.new_receipt.current_sealable}",
        "外部联络席现行匿名结论："
        + ", ".join(f"{view.conclusion_id}@{view.zone_id}"
                    f"({view.present_count}/{view.expected_count})"
                    for view in demo.current_views),
        f"旧 A 授权回查状态：{demo.history_view.status}",
        "不相容全区声明已阻止：" + (demo.blocked_error or "未触发"),
    ]
    if demo.output_files:
        lines.append("已写出核验材料：")
        lines.extend(f"  {path}" for path in demo.output_files.values())
    return "\n".join(lines)
