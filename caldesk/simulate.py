"""合成接待中心：隔断信任分区 × 投屏隔离的脚本化模拟与变异验证。

一条主线（``run_main``）按合成时钟逐条注入：

* caldesk 合法换屋回单（北馆会话合法换入接待室A、南馆会话合法换入接待室B）
  → :class:`~caldesk.partition.RoomScopeRegistry`，作为租约的房间范围证据；
* 隔断实际到位/运动/收起回报 → :class:`PartitionSiteState` 分区决定；
* 两边本地输入、三个屏、三个发布角色、公共演示台账；
* 运动中封禁、部分到位发短约、迟报到达、续期承诺、串区/共用屏/陈旧请求
  封禁、撤权切安全输出等全部判定。

另外两条固定情节：

* ``run_revert``：隔断改回连通后，旧世代租约/旧采样的陈旧请求被封，
  公共演示继续；
* ``run_verification``：只改“实际隔断到位回报”的变异、以及“分区不变但
  撤下投屏人授权”的变异，全部产物（trace JSON / SVG / HTML / 报告）落盘，
  供测试与人工从 *真实输出* 核对分区决定。

纯标准库；图形在 :mod:`caldesk.graphics`。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from .booking import BookingEngine
from .evidence import audit_world
from .model import Series
from .partition import (
    AuthorizationRegistry, CasterGrant, CastRequest,
    ContentItem, LocalInputState, PartitionReport, PartitionSiteState,
    RoomScopeEvidence, RoomScopeRegistry, SCREEN_NORTH, SCREEN_SOUTH,
    SCREEN_SHARED, ScreenIsolationController, TrustLeaseAuthority,
    default_screens,
    ZONE_NORTH, ZONE_SOUTH, ZONE_PUBLIC, PRIVATE, PUBLIC,
    REPORT_FULLY_RETRACTED, REPORT_MOVING, REPORT_ZONE_IN_PLACE,
    Topology,
)
from .scenario import build_world
from .time_utils import local

SIM_DAY = (2026, 12, 8)


def T(hour: int, minute: int = 0, second: int = 0):
    year, month, day = SIM_DAY
    return local(year, month, day, hour, minute).replace(second=second)


# 合成素材（全部为虚构内容，不含任何真实当事人信息）
CONTENT = {
    "PUB-DEMO-01": ContentItem(
        "PUB-DEMO-01", "合成接待中心 · 公共演示片", PUBLIC,
        description="中心介绍与接待流程的公共演示，可在共用屏播放"),
    "PRIV-N-01": ContentItem(
        "PRIV-N-01", "北室 12/8 会谈投屏（合成私密素材）", PRIVATE,
        origin_zone=ZONE_NORTH,
        description="北馆两间咨询室之一的会谈内容，仅限北室授权私密屏"),
    "PRIV-S-01": ContentItem(
        "PRIV-S-01", "南室 12/8 会谈投屏（合成私密素材）", PRIVATE,
        origin_zone=ZONE_SOUTH,
        description="南馆会谈内容，仅限南室授权私密屏"),
}


@dataclass
class SiteBundle:
    world: object
    audit: object
    scopes: RoomScopeRegistry
    site: PartitionSiteState
    authz: AuthorizationRegistry
    authority: TrustLeaseAuthority
    controller: ScreenIsolationController
    receipt_n: object
    receipt_s: object


def build_evidence_world():
    """用真实 caldesk 引擎产生两份合法换屋回单，把两个隔断侧钉到房间。"""
    world = build_world()
    session_at = T(9, 0)

    # 北馆：north-biweekly 的 11/18 原实例合法改到 12/8 09:00、接待室A
    receipt_n = world.engine.reschedule_instance(
        "north-biweekly", local(2026, 11, 18, 10, 0),
        session_at, "接待室A")

    # 南馆：在接待室B 建一条 08:00 单次日程，再由 desk-south 合法改到 09:00
    south_series = Series(
        uid="south-partition", room=world.rooms["接待室B"],
        owner="desk-south", summary="南室隔断会谈（合成）", guest="当事人庚",
        start=T(8, 0), end=T(9, 0),
        rrule={"FREQ": "WEEKLY", "COUNT": "1"})
    world.south.add_series(south_series)
    engine_south = BookingEngine("desk-south", list(world.rooms.values()),
                                 [world.south])
    receipt_s = engine_south.reschedule_instance(
        "south-partition", T(8, 0), session_at, "接待室B")

    audit = audit_world(world)
    scopes = RoomScopeRegistry([
        RoomScopeEvidence(uid=receipt_n.uid,
                          receipt_id=receipt_n.receipt_id,
                          room_name=receipt_n.new_room,
                          start=receipt_n.new_start),
        RoomScopeEvidence(uid=receipt_s.uid,
                          receipt_id=receipt_s.receipt_id,
                          room_name=receipt_s.new_room,
                          start=receipt_s.new_start),
    ])
    return world, audit, scopes, receipt_n, receipt_s


def build_bundle(initial_topology: str = "joined",
                 lease_ttl: timedelta = timedelta(seconds=120)) -> SiteBundle:
    world, audit, scopes, receipt_n, receipt_s = build_evidence_world()

    if initial_topology == "divided":
        initial_reports = [
            PartitionReport("R-INIT-N", T(8, 55), REPORT_ZONE_IN_PLACE,
                            zone=ZONE_NORTH, note="开场前北室隔断段已到位"),
            PartitionReport("R-INIT-S", T(8, 55), REPORT_ZONE_IN_PLACE,
                            zone=ZONE_SOUTH, note="开场前南室隔断段已到位"),
        ]
    else:
        initial_reports = [
            PartitionReport("R-INIT-J", T(8, 55), REPORT_FULLY_RETRACTED,
                            note="开场前隔断收起，两间屋连成公共区"),
        ]

    site = PartitionSiteState(initial_reports=initial_reports)
    grants = [
        CasterGrant(
            grant_id="G-CAST-N", caster_id="caster-n",
            display_name="北室投屏人·林（合成角色）",
            zones=frozenset({ZONE_NORTH}), classes=frozenset({PRIVATE, PUBLIC}),
            granted_at=T(8, 0), expires_at=T(18, 0), room_name="接待室A"),
        CasterGrant(
            grant_id="G-CAST-S", caster_id="caster-s",
            display_name="南室投屏人·赵（合成角色）",
            zones=frozenset({ZONE_SOUTH}), classes=frozenset({PRIVATE, PUBLIC}),
            granted_at=T(8, 0), expires_at=T(18, 0), room_name="接待室B"),
        CasterGrant(
            grant_id="G-CAST-PUB", caster_id="caster-pub",
            display_name="公共屏发布员·中心台（合成角色）",
            zones=frozenset({ZONE_PUBLIC}), classes=frozenset({PUBLIC}),
            granted_at=T(8, 0), expires_at=T(18, 0), room_name="公共区"),
    ]
    authz = AuthorizationRegistry(grants)
    screen_map = default_screens()
    authority = TrustLeaseAuthority(site, authz, screen_map, scopes=scopes,
                                    ttl=lease_ttl)
    controller = ScreenIsolationController(
        site, authz, authority, contents=dict(CONTENT), screens=screen_map)
    controller.set_local_input("north", LocalInputState(
        side="north", input_id="IN-N-1", material_id="PRIV-N-01",
        source="北室本地会谈控制台", sampled_at=T(9, 0)))
    controller.set_local_input("south", LocalInputState(
        side="south", input_id="IN-S-1", material_id="PRIV-S-01",
        source="南室本地会谈控制台", sampled_at=T(9, 0)))
    return SiteBundle(world=world, audit=audit, scopes=scopes, site=site,
                      authz=authz, authority=authority, controller=controller,
                      receipt_n=receipt_n, receipt_s=receipt_s)


# ---------------------------------------------------------------------------
# 脚本记录器
# ---------------------------------------------------------------------------

@dataclass
class Step:
    key: str
    at: str
    label: str
    kind: str
    zone: dict
    detail: str = ""
    outcome: dict | None = None
    frames: list[dict] = field(default_factory=list)
    decisions: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return self.__dict__


class ScriptedRun:
    def __init__(self, scenario: str, mutation: str | None = None,
                 initial_topology: str = "joined",
                 lease_ttl: timedelta = timedelta(seconds=120)) -> None:
        self.scenario = scenario
        self.mutation = mutation or "baseline"
        self.bundle = build_bundle(initial_topology, lease_ttl)
        self.ctrl = self.bundle.controller
        self.site = self.bundle.site
        self.authz = self.bundle.authz
        self.authority = self.bundle.authority
        self.steps: list[Step] = []
        self._dec_count = 0

    def record(self, key: str, at, label: str, kind: str,
               detail: str = "", outcome=None) -> Step:
        new_decisions = [d.to_dict()
                         for d in self.ctrl.decisions[self._dec_count:]]
        self._dec_count = len(self.ctrl.decisions)
        zone = self.site.decide(at).to_dict()
        frames = [f.to_dict() for f in self.ctrl.frames.values()]
        step = Step(key=key, at=at.isoformat(), label=label, kind=kind,
                    zone=zone, detail=detail,
                    outcome=outcome.to_dict() if hasattr(outcome, "to_dict")
                    else outcome,
                    frames=frames, decisions=new_decisions)
        self.steps.append(step)
        return step

    def result(self, extra: dict | None = None) -> dict:
        errors = self.ctrl.verify_invariants()
        data = {
            "scenario": self.scenario,
            "mutation": self.mutation,
            "clock_day": f"{SIM_DAY[0]}-{SIM_DAY[1]:02d}-{SIM_DAY[2]:02d}",
            "evidence_audit": self.bundle.audit.to_dict(),
            "legal_receipts": [
                {"receipt_id": self.bundle.receipt_n.receipt_id,
                 "uid": self.bundle.receipt_n.uid,
                 "action": self.bundle.receipt_n.action,
                 "new_start": self.bundle.receipt_n.new_start.isoformat(),
                 "new_room": self.bundle.receipt_n.new_room},
                {"receipt_id": self.bundle.receipt_s.receipt_id,
                 "uid": self.bundle.receipt_s.uid,
                 "action": self.bundle.receipt_s.action,
                 "new_start": self.bundle.receipt_s.new_start.isoformat(),
                 "new_room": self.bundle.receipt_s.new_room},
            ],
            "zone_log": [z.to_dict() for z in self.site.zone_log],
            "steps": [s.to_dict() for s in self.steps],
            "trace": self.ctrl.trace_dict(),
            "invariant_errors": errors,
        }
        if extra:
            data.update(extra)
        return data


# ---------------------------------------------------------------------------
# 主线：转场迟报 + 一条获准私密显示 + 一条公共演示 + 各类封禁/变异
# ---------------------------------------------------------------------------

def run_main(mutation: str | None = None) -> dict:
    """mutation: None/'baseline' | 'report_unconfirmed'（只改隔断回报）
    | 'revoke_north'（分区不变，撤北室投屏人授权）。"""
    run = ScriptedRun("main", mutation=mutation)
    c, site, authz, auth = run.ctrl, run.site, run.authz, run.authority

    run.record("inputs", T(9, 0),
               "两屋控制台登记各自当前本地输入；角色与公共台账由隔离控制持有",
               "setup",
               "north→PRIV-N-01（接待室A）；south→PRIV-S-01（接待室B）")

    # 1) 保留的一条公共演示：中心共用屏播出，进入已播公共资料台账
    d_pub = c.route(CastRequest(
        "REQ-PUB-01", T(9, 0, 30), SCREEN_SHARED, "caster-pub",
        "PUB-DEMO-01", switch_seq=1))
    run.record("public_demo", T(9, 0, 30),
               "公共演示《合成接待中心·公共演示片》在共用屏获准播出",
               "cast-public", d_pub.reason, d_pub)

    # 2) 隔断开始移动：实际位置不确定
    rep_move = PartitionReport("R-MOVE-1", T(9, 2), REPORT_MOVING,
                               note="中控发出移隔断指令，运动传感器回报")
    site.apply_report(rep_move)
    sw_move = c.reconcile(T(9, 2), "partition-moving")
    run.record("move_start", T(9, 2),
               "隔断移动回报到达：分区决定 UNKNOWN，失败关闭",
               "report", "运动中不确认任何私密分区",
               {"report": rep_move.to_dict(),
                "safety_switches": [s.to_dict() for s in sw_move]})

    # 3) 运动中申请北室私密短租约 → 拒
    ld = auth.issue(T(9, 2, 30), zone_id=ZONE_NORTH, screen_id=SCREEN_NORTH,
                    content_class=PRIVATE, caster_id="caster-n",
                    program_id="PROG-N-01", scope_uid="north-biweekly")
    run.record("lease_n_during_move", T(9, 2, 30),
               "位置未确认：场地侧拒绝签发北室私密显示租约",
               "lease-deny", ld.detail, ld)

    # 4) 无租约直投北室私密屏 → 封
    d_nolease = c.route(CastRequest(
        "REQ-N-GREEDY-1", T(9, 2, 40), SCREEN_NORTH, "caster-n",
        "PRIV-N-01"))
    run.record("cast_n_no_lease", T(9, 2, 40),
               "客户端无租约直投北室私密屏 → 实际封禁",
               "cast-block", d_nolease.reason, d_nolease)

    # 5) 北室私密内容发往中心共用屏 → 硬禁（任何分区状态）
    d_shared = c.route(CastRequest(
        "REQ-CROSS-PUB-1", T(9, 2, 50), SCREEN_SHARED, "caster-n",
        "PRIV-N-01"))
    run.record("cast_n_to_shared", T(9, 2, 50),
               "北室会谈内容试图上共用屏 → BLOCK_PRIVATE_TO_SHARED",
               "cast-block", d_shared.reason, d_shared)

    # 6) 较早的一侧（北）隔断到位回报先到 → PARTIAL，北是可信窄区
    rep_n = PartitionReport("R-N-INPLACE", T(9, 3),
                           REPORT_ZONE_IN_PLACE, zone=ZONE_NORTH,
                           note="北室侧隔断段到位（先于南室反馈）")
    site.apply_report(rep_n)
    sw_n = c.reconcile(T(9, 3), "north-in-place")
    run.record("north_in_place", T(9, 3),
               "北室侧到位回报到达：PARTIAL，仅北室分区可信，可领短时租约",
               "report", "南室仍未确认",
               {"report": rep_n.to_dict(),
                "safety_switches": [s.to_dict() for s in sw_n]})

    # 7) 签发北室 120 秒短时显示租约（绑定世代/屏/角色/换屋回单）
    ld_n = auth.issue(T(9, 3, 10), zone_id=ZONE_NORTH,
                      screen_id=SCREEN_NORTH, content_class=PRIVATE,
                      caster_id="caster-n", program_id="PROG-N-01",
                      scope_uid="north-biweekly")
    lease_n = ld_n.lease
    run.record("lease_n_1", T(9, 3, 10),
               "向北室已确认分区签发 120s 显示租约（使用保证）",
               "lease-issue", ld_n.detail, ld_n)

    # 8) 保留的一条实际获准私密显示：北室会谈上北室私密屏，并立节目承诺
    d_n_live = c.route(CastRequest(
        "REQ-N-LIVE-1", T(9, 3, 20), SCREEN_NORTH, "caster-n",
        "PRIV-N-01", lease_id=lease_n.lease_id,
        client_zone_generation=1, switch_seq=1))
    c.commit_program("COMMIT-N-1", "PROG-N-01", "PRIV-N-01",
                     ZONE_NORTH, SCREEN_NORTH, "caster-n", T(9, 3, 20))
    run.record("north_private_live", T(9, 3, 20),
               "★ 一条实际获准的私密显示：北室会谈在授权私密屏播出",
               "cast-allow", d_n_live.reason, d_n_live)

    # 9) 南室反馈迟来：租约拒发、直投封禁、跨区串投封禁
    ld_s_try = auth.issue(T(9, 4), zone_id=ZONE_SOUTH,
                          screen_id=SCREEN_SOUTH, content_class=PRIVATE,
                          caster_id="caster-s", program_id="PROG-S-01",
                          scope_uid="south-partition")
    run.record("lease_s_unconfirmed", T(9, 4),
               "南室隔断反馈迟来：南分区未确认，不发短约",
               "lease-deny", ld_s_try.detail, ld_s_try)

    d_s_block = c.route(CastRequest(
        "REQ-S-TRY-1", T(9, 4, 10), SCREEN_SOUTH, "caster-s",
        "PRIV-S-01"))
    run.record("south_cast_blocked", T(9, 4, 10),
               "南室内容在分区未确认时请求投屏 → 封禁",
               "cast-block", d_s_block.reason, d_s_block)

    d_cross = c.route(CastRequest(
        "REQ-CROSS-ZONE-1", T(9, 4, 20), SCREEN_SOUTH, "caster-s",
        "PRIV-N-01", switch_seq=2))
    run.record("cross_zone_blocked", T(9, 4, 20),
               "把北室私密素材串到南室屏 → BLOCK_CROSS_ZONE",
               "cast-block", d_cross.reason, d_cross)

    # 10) 北室租约第一次续期：仍有效节目继续承诺
    rn1 = auth.renew(lease_n.lease_id, T(9, 4, 40))
    run.record("renew_n_1", T(9, 4, 40),
               "北室短约续期 #1（重采分区/角色/换屋范围均成立）",
               "lease-renew", rn1.detail, rn1)

    # 11) 每次切屏都按当前分区再校验：北室节目继续
    d_n_sw2 = c.route(CastRequest(
        "REQ-N-SWITCH-2", T(9, 5, 20), SCREEN_NORTH, "caster-n",
        "PRIV-N-01", lease_id=lease_n.lease_id,
        client_zone_generation=1, switch_seq=2))
    run.record("north_switch_continue", T(9, 5, 20),
               "切屏时输出端采到北分区 gen=1，租约有效 → 受限展示继续",
               "cast-allow", d_n_sw2.reason, d_n_sw2)

    # 12) 续期 #2，跨过南室迟报时刻
    rn2 = auth.renew(lease_n.lease_id, T(9, 6, 0))
    run.record("renew_n_2", T(9, 6, 0),
               "北室短约续期 #2，有效期延到 09:08",
               "lease-renew", rn2.detail, rn2)

    # 13) 变异 M2：分区回报完全不动，仅撤下北室投屏人授权
    if mutation == "revoke_north":
        grant = authz.revoke_caster(
            "caster-n", T(9, 6, 30), "现场演练：撤下北室投屏人发布授权")
        sw_rev = c.reconcile(T(9, 6, 30), "caster-revoked")
        run.record("revoke_north_caster", T(9, 6, 30),
                   "变异 M2：可信分区保持不变，仅撤下北室投屏人授权",
                   "revoke", "授权撤销立即生效，北室私密屏切安全输出",
                   {"grant": grant.to_dict() if grant else None,
                    "safety_switches": [s.to_dict() for s in sw_rev]})

    # 14) 南室迟来回报；变异 M1 只把这一条实际回报换成“仍在运动”
    if mutation == "report_unconfirmed":
        rep_s = PartitionReport(
            "R-S-MUT-900", T(9, 7), REPORT_MOVING,
            note="变异 M1：唯一改动——南室实际隔断到位回报被替换为运动中")
        label = "变异 M1：仅改实际隔断到位回报，南室仍报运动中"
        kind = "report-mutation"
    else:
        rep_s = PartitionReport(
            "R-S-INPLACE", T(9, 7), REPORT_ZONE_IN_PLACE, zone=ZONE_SOUTH,
            note="迟来 4 分钟的南室隔断到位回报")
        label = "迟来回报到达：南室隔断到位 → DIVIDED，两侧可信分区成立"
        kind = "report"
    site.apply_report(rep_s)
    sw_s = c.reconcile(T(9, 7), "south-report")
    run.record("south_report", T(9, 7), label, kind,
               "分区决定由真实回报重新推导",
               {"report": rep_s.to_dict(),
                "safety_switches": [s.to_dict() for s in sw_s]})

    # 15) 南室领约并播出（基线/撤权变异中成立；回报变异中被拒）
    ld_s = auth.issue(T(9, 7, 20), zone_id=ZONE_SOUTH,
                      screen_id=SCREEN_SOUTH, content_class=PRIVATE,
                      caster_id="caster-s", program_id="PROG-S-01",
                      scope_uid="south-partition")
    run.record("lease_s_1", T(9, 7, 20),
               "南室确认后领取 120s 短时显示租约",
               "lease-issue" if ld_s.ok else "lease-deny",
               ld_s.detail, ld_s)
    if ld_s.ok:
        d_s_live = c.route(CastRequest(
            "REQ-S-LIVE-1", T(9, 7, 30), SCREEN_SOUTH, "caster-s",
            "PRIV-S-01", lease_id=ld_s.lease.lease_id,
            client_zone_generation=1, switch_seq=1))
        c.commit_program("COMMIT-S-1", "PROG-S-01", "PRIV-S-01",
                         ZONE_SOUTH, SCREEN_SOUTH, "caster-s", T(9, 7, 30))
        run.record("south_private_live", T(9, 7, 30),
                   "南室迟报恢复后，其私密显示在授权屏获准",
                   "cast-allow", d_s_live.reason, d_s_live)
    else:
        d_s_try = c.route(CastRequest(
            "REQ-S-LIVE-TRY", T(9, 7, 30), SCREEN_SOUTH, "caster-s",
            "PRIV-S-01"))
        run.record("south_cast_after_mutation", T(9, 7, 30),
                   "回报变异下南室私密投屏仍被封禁",
                   "cast-block", d_s_try.reason, d_s_try)

    # 16) 北室续期 #3（跨迟报后的全局世代推进；撤权/变异下被拒）
    rn3 = auth.renew(lease_n.lease_id, T(9, 7, 50))
    run.record("renew_n_3", T(9, 7, 50),
               "北室短约续期 #3：扩面世代重新锚定；撤权/未确认则拒",
               "lease-renew" if rn3.ok else "lease-deny",
               rn3.detail, rn3)

    # 17) 北室最终切屏请求
    d_n_final = c.route(CastRequest(
        "REQ-N-FINAL", T(9, 8, 10), SCREEN_NORTH, "caster-n",
        "PRIV-N-01", lease_id=lease_n.lease_id,
        client_zone_generation=1, switch_seq=3))
    run.record("north_final_switch", T(9, 8, 10),
               "北室最后一次切屏：基线继续；撤权后封；回报变异后封",
               "cast-allow" if d_n_final.allowed else "cast-block",
               d_n_final.reason, d_n_final)

    # 18) 终态自检
    errors = c.verify_invariants()
    run.record("invariant_check", T(9, 8, 30),
               "安全不变量自检：无私密上共用屏、每次私密显示都有有效租约",
               "check", f"违规 {len(errors)} 条",
               {"errors": errors,
                "public_materials": c.public_materials_broadcast(),
                "ledger_size": len(c.public_ledger)})
    return run.result()


# ---------------------------------------------------------------------------
# 改回情节：陈旧请求必须被实际封禁，公共输出保持
# ---------------------------------------------------------------------------

def run_revert() -> dict:
    run = ScriptedRun("revert", mutation="baseline", initial_topology="divided",
                      lease_ttl=timedelta(seconds=300))
    c, site, auth = run.ctrl, run.site, run.authority

    run.record("init_divided", T(8, 59),
               "开场即 DIVIDED：两侧隔断到位，各有私密分区",
               "setup", "zone=DIVIDED gen N=S=1")

    d_pub = c.route(CastRequest(
        "REQ-RV-PUB-1", T(9, 0, 30), SCREEN_SHARED, "caster-pub",
        "PUB-DEMO-01", switch_seq=1))
    run.record("public_demo_before_revert", T(9, 0, 30),
               "改回前公共演示在共用屏播出", "cast-public",
               d_pub.reason, d_pub)

    ld_n = auth.issue(T(9, 1), zone_id=ZONE_NORTH, screen_id=SCREEN_NORTH,
                      content_class=PRIVATE, caster_id="caster-n",
                      program_id="PROG-RV-N", scope_uid="north-biweekly")
    lease_n = ld_n.lease
    d_live = c.route(CastRequest(
        "REQ-RV-N-LIVE", T(9, 1, 10), SCREEN_NORTH, "caster-n",
        "PRIV-N-01", lease_id=lease_n.lease_id,
        client_zone_generation=1, client_epoch=1))
    c.commit_program("COMMIT-RV-N", "PROG-RV-N", "PRIV-N-01",
                     ZONE_NORTH, SCREEN_NORTH, "caster-n", T(9, 1, 10))
    run.record("north_private_before_revert", T(9, 1, 10),
               "改回前北室私密显示获准（旧世代 epoch=1/gen=1）",
               "cast-allow", d_live.reason, d_live)

    rep_move = PartitionReport("R-RV-MOVE", T(9, 2), REPORT_MOVING,
                               note="隔断开始打开")
    site.apply_report(rep_move)
    sw1 = c.reconcile(T(9, 2), "revert-moving")
    run.record("revert_moving", T(9, 2),
               "隔断移动中：位置不确定，北室私密屏切安全输出",
               "report", "fail-closed",
               {"report": rep_move.to_dict(),
                "safety_switches": [s.to_dict() for s in sw1]})

    rep_open = PartitionReport("R-RV-JOIN", T(9, 4), REPORT_FULLY_RETRACTED,
                               note="隔断完全收起，改回连通公共区")
    site.apply_report(rep_open)
    sw2 = c.reconcile(T(9, 4), "revert-joined")
    run.record("revert_joined", T(9, 4),
               "改回 JOINED：N/S 逐区分代推进到 2，旧租约世代失效",
               "report", "旧私密分区不再存在",
               {"report": rep_open.to_dict(),
                "safety_switches": [s.to_dict() for s in sw2]})

    # 陈旧请求 1：客户端还带着旧切屏采样世代 1 自动重试
    d_stale_sample = c.route(CastRequest(
        "REQ-RV-STALE-SAMPLE", T(9, 4, 30), SCREEN_NORTH, "caster-n",
        "PRIV-N-01", lease_id=lease_n.lease_id,
        client_zone_generation=1, client_epoch=1, channel="auto-retry"))
    run.record("stale_request_sample", T(9, 4, 30),
               "改回后旧采样的自动重试 → BLOCK_STALE_GENERATION",
               "cast-block", d_stale_sample.reason, d_stale_sample)

    # 陈旧请求 2：只带旧租约（无客户端世代），旧租约已被标 STALE
    d_stale_lease = c.route(CastRequest(
        "REQ-RV-STALE-LEASE", T(9, 4, 45), SCREEN_NORTH, "caster-n",
        "PRIV-N-01", lease_id=lease_n.lease_id, channel="auto-retry"))
    run.record("stale_request_lease", T(9, 4, 45),
               "改回后复用旧租约的请求 → 封禁（无公共区私密分区/旧世代）",
               "cast-block", d_stale_lease.reason, d_stale_lease)

    # 安全输出底座：公共演示在改回后继续（可重新播已播公共资料）
    d_pub_after = c.route(CastRequest(
        "REQ-RV-PUB-AFTER", T(9, 5), SCREEN_SHARED, "caster-pub",
        "PUB-DEMO-01", switch_seq=2))
    run.record("public_continues_after_revert", T(9, 5),
               "改回后公共演示继续上共用屏（对公共节目持续承诺）",
               "cast-public", d_pub_after.reason, d_pub_after)

    # 重新采区后的全新私密请求：JOINED 下无私密分区，租约拒签、请求封禁
    ld_new = auth.issue(T(9, 5, 20), zone_id=ZONE_NORTH,
                        screen_id=SCREEN_NORTH, content_class=PRIVATE,
                        caster_id="caster-n", program_id="PROG-RV-N2",
                        scope_uid="north-biweekly")
    run.record("new_lease_denied_joined", T(9, 5, 20),
               "重新采区后申请新私密租约 → JOINED 无私密分区，拒",
               "lease-deny", ld_new.detail, ld_new)
    d_fresh = c.route(CastRequest(
        "REQ-RV-FRESH-PRIV", T(9, 5, 30), SCREEN_NORTH, "caster-n",
        "PRIV-N-01", client_zone_generation=2, client_epoch=3))
    run.record("fresh_private_blocked_joined", T(9, 5, 30),
               "新采样下的私密请求仍被封禁（公共区不消费私密素材）",
               "cast-block", d_fresh.reason, d_fresh)

    errors = c.verify_invariants()
    run.record("invariant_check", T(9, 5, 40), "不变量自检", "check",
               f"违规 {len(errors)} 条", {"errors": errors})
    return run.result()


# ---------------------------------------------------------------------------
# 验证总装：跑全部情节、写真实产物、给出可机读结论
# ---------------------------------------------------------------------------

def _count_codes(result: dict) -> dict[str, int]:
    counts: dict[str, int] = {}
    for d in result["trace"]["decisions"]:
        key = f"{d['action']}:{d['reason_code']}"
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def run_verification(out_dir: str | Path) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    baseline = run_main("baseline")
    mut_report = run_main("report_unconfirmed")
    mut_revoke = run_main("revoke_north")
    revert = run_revert()

    runs = {"main_baseline": baseline,
            "main_report_mutation": mut_report,
            "main_revoke_mutation": mut_revoke,
            "revert": revert}
    for name, data in runs.items():
        (out / f"trace_{name}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8")

    # 图形产物（延迟导入，保持领域模块无图形依赖）
    from .graphics import write_storyboard_svg, write_html_player, write_text_trace
    write_storyboard_svg(baseline, out / "partition_storyboard.svg")
    write_html_player(baseline, out / "partition_sim.html")
    write_text_trace(baseline, out / "trace_main.txt")
    write_text_trace(revert, out / "trace_revert.txt", title="改回陈旧请求情节")

    def step_by_key(data: dict, key: str) -> dict:
        return next(s for s in data["steps"] if s["key"] == key)

    base_final_zone = step_by_key(baseline, "invariant_check")["zone"]["topology"]
    mut_report_final_zone = step_by_key(mut_report, "invariant_check")["zone"]["topology"]
    revoke_final_zone = step_by_key(mut_revoke, "invariant_check")["zone"]["topology"]
    base_south_live = any(s["key"] == "south_private_live" for s in baseline["steps"])
    mut_south_live = any(s["key"] == "south_private_live" for s in mut_report["steps"])
    base_n_final = step_by_key(baseline, "north_final_switch")["decisions"][-1]
    rev_n_final = step_by_key(mut_revoke, "north_final_switch")["decisions"][-1]
    revoke_switch = [s for s in mut_revoke["trace"]["safety_switches"]
                     if s["screen_id"] == SCREEN_NORTH]
    revert_stale_codes = [d["reason_code"] for d in revert["trace"]["decisions"]
                          if not d["allowed"] and "STALE" in d["reason_code"]]
    revert_pub_after = any(
        d["allowed"] and d["classification"] == PUBLIC
        for d in revert["trace"]["decisions"]
        if d["at"] >= "2026-12-08T09:05")
    base_private_allow = [d for d in baseline["trace"]["decisions"]
                          if d["allowed"] and d["classification"] == PRIVATE]
    base_public_allow = [d for d in baseline["trace"]["decisions"]
                         if d["allowed"] and d["classification"] == PUBLIC]

    checks = [
        {"name": "合法换屋回单与对外房间一致（证据审计）",
         "ok": baseline["evidence_audit"]["consistent"],
         "detail": f"{len(baseline['evidence_audit']['checks'])} 条回单全部核对通过"},
        {"name": "基线终态分区为 DIVIDED（真实输出可见分区决定）",
         "ok": base_final_zone == Topology.DIVIDED.value,
         "detail": f"invariant_check.zone.topology={base_final_zone}"},
        {"name": "保留一条实际获准的私密显示",
         "ok": len(base_private_allow) >= 2 and base_n_final["allowed"],
         "detail": f"基线获准私密判定 {len(base_private_allow)} 条，"
                   f"终态北屏决策={base_n_final['reason_code']}"},
        {"name": "保留一条公共演示且进入公共台账",
         "ok": len(base_public_allow) >= 1
               and any(e["material_id"] == "PUB-DEMO-01"
                       for e in baseline["trace"]["public_ledger"]),
         "detail": f"公共获准 {len(base_public_allow)} 条，台账 "
                   f"{len(baseline['trace']['public_ledger'])} 条，"
                   f"已播资料={baseline['trace']['public_ledger'][0]['material_id'] if baseline['trace']['public_ledger'] else '-'}"},
        {"name": "M1 仅改隔断回报：分区决定随之改变（DIVIDED→UNKNOWN）",
         "ok": mut_report_final_zone == Topology.UNKNOWN.value
               and base_final_zone != mut_report_final_zone,
         "detail": f"基线={base_final_zone}，回报变异={mut_report_final_zone}"},
        {"name": "M1 回报变异下南室私密显示不成立",
         "ok": (not mut_south_live) and base_south_live,
         "detail": f"基线 south_private_live={base_south_live}，"
                   f"变异后={mut_south_live}"},
        {"name": "M2 撤投屏人授权但可信分区不变（仍 DIVIDED）",
         "ok": revoke_final_zone == Topology.DIVIDED.value,
         "detail": f"撤权运行终态 zone={revoke_final_zone}，"
                   f"与基线 {base_final_zone} 相同"},
        {"name": "M2 撤权后北室私密请求被 NO_ROLE 封禁且屏切安全输出",
         "ok": (not rev_n_final["allowed"])
               and rev_n_final["reason_code"] == "BLOCK_NO_PUBLISH_ROLE"
               and bool(revoke_switch)
               and revoke_switch[0]["reason_code"] == "BLOCK_NO_PUBLISH_ROLE",
         "detail": f"终判={rev_n_final['reason_code']}，"
                   f"安全切换 {len(revoke_switch)} 条"},
        {"name": "改回后陈旧请求被 STALE 封禁",
         "ok": bool(revert_stale_codes),
         "detail": f"陈旧判定码={sorted(set(revert_stale_codes))}"},
        {"name": "改回后公共演示继续（安全输出底座）",
         "ok": revert_pub_after,
         "detail": "09:05 后仍有 PUBLIC RENDER 决策"},
        {"name": "全部情节安全不变量零违规",
         "ok": all(not r["invariant_errors"] for r in runs.values()),
         "detail": "; ".join(f"{n}:{r['invariant_errors']}" for n, r in runs.items())},
    ]
    report = {
        "generated_for": "可移隔断信任分区×投屏隔离合成模拟",
        "artifacts_dir": str(out),
        "runs": {name: {"mutation": r["mutation"],
                         "zone_final": step_by_key(r, "invariant_check")["zone"]["topology"],
                         "decision_counts": _count_codes(r),
                         "invariant_errors": r["invariant_errors"]}
                 for name, r in runs.items()},
        "checks": checks,
        "all_passed": all(c["ok"] for c in checks),
    }
    (out / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "verification_report.md").write_text(
        render_verification_markdown(report), encoding="utf-8")
    return report


def render_verification_markdown(report: dict) -> str:
    lines = [
        "# 隔断信任分区 × 投屏隔离 —— 模拟验证报告",
        "",
        f"产物目录：`{report['artifacts_dir']}`",
        "",
        "## 核对结论",
        "",
        "| # | 验证项 | 结果 | 证据 |",
        "| --- | --- | --- | --- |",
    ]
    for i, c in enumerate(report["checks"], 1):
        lines.append(f"| {i} | {c['name']} | "
                     f"{'✅ PASS' if c['ok'] else '❌ FAIL'} | {c['detail']} |")
    lines += ["", f"**总判定：{'全部通过' if report['all_passed'] else '存在失败项'}**", "",
              "## 各运行判定计数（action:reason_code）", ""]
    for name, info in report["runs"].items():
        lines.append(f"### {name}（mutation={info['mutation']}，"
                     f"终态分区={info['zone_final']}）")
        for code, n in info["decision_counts"].items():
            lines.append(f"- `{code}` × {n}")
        lines.append("")
    lines += [
        "## 复现",
        "",
        "```bash",
        "python3 -m caldesk.cli audit                       # 回单↔对外房间核对（D2/D3）",
        "python3 known_issues/room.py && python3 known_issues/rebook.py",
        "python3 -m caldesk.cli partition-demo sim_output   # 主线图形与轨迹",
        "python3 -m caldesk.cli verify-partition sim_output # 四类情节+变异验证落盘",
        "python3 -m unittest discover -s tests -v",
        "```",
        "",
        "图形：`partition_storyboard.svg`（关键帧故事板）、"
        "`partition_sim.html`（可逐步播放的合成平面图）；"
        "逐判定证据：`trace_*.json`、`trace_main.txt`。",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    import sys
    argv = argv if argv is not None else sys.argv[1:]
    out_dir = argv[0] if argv else "sim_output"
    report = run_verification(out_dir)
    print(json.dumps({"all_passed": report["all_passed"],
                      "artifacts": report["artifacts_dir"],
                      "checks": [(c["name"], c["ok"]) for c in report["checks"]]},
                     ensure_ascii=False, indent=2))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
