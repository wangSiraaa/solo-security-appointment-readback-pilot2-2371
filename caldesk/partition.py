"""可移隔断 · 信任分区租期 · 独立投屏隔离控制（合成接待中心）。

题面模型
========

合成接待中心用一扇可移隔断把两间咨询屋（北室=接待室A、南室=接待室B）
连成公共区，或分成两个私密区。三条证据必须指向同一个分区决定：

1. **实际位置**：场地侧只承认来自隔断控制器的“到位/打开/运动中”回报，
   并按回报流推导当前信任分区与逐区分代（zone generation）；
2. **门侧授权 / 发布角色**：每个投屏人（caster）的授权绑定分区、
   内容密级与有效期，撤权立即生效；
3. **投屏区**：每块屏固定锚定一个分区（北室私密屏 / 南室私密屏 /
   中心共用屏），私密素材只能在 *当前已确认的同名分区* 的授权屏上、
   持有效短租约消费。

失败关闭（fail-closed）
-----------------------

* 隔断运动中、回报未到或部分到位：未确认分区不签发私密租约，私密串区
  与发往共用屏的请求一律实际封禁；
* 隔断改回（分区世代推进）后，携带旧世代/旧租约的陈旧请求被封禁；
* 投屏人授权被撤：分区决定保持不变，但该角色的私密显示立即切安全输出；
* 公共素材在任何分区状态下都可上共用屏，公共演示与公共台账不受影响。

转场策略（本题二选一，本实现选 **短时显示租约**）
--------------------------------------------------

已经“隔断到位”的一侧可领 TTL 很短（默认 120 秒）的显示租约，租约
绑定逐区分代；只要到位事实、角色授权、换屋范围仍成立，输出端可在
每次切屏/发布时按采到的当前分区重新校验并续期，使“已确认能继续的
受限展示”对仍有效节目持续承诺。另一侧回报迟来期间，它不领租约、
不显示私密内容；迟报到达后再签发新租约恢复。隔断一旦改回，旧世代
租约失效，输出端主动切安全输出。

本模块只做领域判定与轨迹，不依赖图形/文件；图形与脚本在
:mod:`caldesk.simulate` / :mod:`caldesk.graphics`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum

# ---------------------------------------------------------------------------
# 常量与词汇
# ---------------------------------------------------------------------------

ZONE_NORTH = "zone-north"     # 北室（接待室A），隔断到位时为私密区
ZONE_SOUTH = "zone-south"     # 南室（接待室B），隔断到位时为私密区
ZONE_PUBLIC = "zone-public"   # 隔断收起后两间屋连成的公共区

PRIVATE = "PRIVATE"
PUBLIC = "PUBLIC"

SCREEN_NORTH = "screen-north-private"
SCREEN_SOUTH = "screen-south-private"
SCREEN_SHARED = "screen-shared"

# 隔断回报种类
REPORT_MOVING = "PARTITION_MOVING"          # 隔断开始移动，位置暂不确定
REPORT_ZONE_IN_PLACE = "ZONE_IN_PLACE"       # 某一侧隔断段实际到位
REPORT_ZONE_OPEN = "ZONE_OPEN"              # 某一侧隔断段打开
REPORT_FULLY_RETRACTED = "FULLY_RETRACTED"   # 整机收起，连成公共区

# 判定结果码（同时是真实输出里的 reason_code）
OK = "OK"
BLOCK_PRIVATE_TO_SHARED = "BLOCK_PRIVATE_TO_SHARED"
BLOCK_CROSS_ZONE = "BLOCK_CROSS_ZONE"
BLOCK_PARTITION_UNCONFIRMED = "BLOCK_PARTITION_UNCONFIRMED"
BLOCK_NO_PRIVATE_ZONE = "BLOCK_NO_PRIVATE_ZONE"
BLOCK_NO_ROLE = "BLOCK_NO_PUBLISH_ROLE"
BLOCK_GRANT_SCOPE = "BLOCK_GRANT_SCOPE"
BLOCK_GRANT_EXPIRED = "BLOCK_GRANT_EXPIRED"
BLOCK_LEASE_MISSING = "BLOCK_LEASE_MISSING"
BLOCK_LEASE_EXPIRED = "BLOCK_LEASE_EXPIRED"
BLOCK_LEASE_REVOKED = "BLOCK_LEASE_REVOKED"
BLOCK_LEASE_BINDING = "BLOCK_LEASE_BINDING"
BLOCK_STALE_GENERATION = "BLOCK_STALE_GENERATION"
BLOCK_SCOPE_SUPERSEDED = "BLOCK_SCOPE_SUPERSEDED"
DENY_NO_TRUSTED_ZONE = "DENY_NO_TRUSTED_ZONE"
DENY_GRANT_INACTIVE = "DENY_GRANT_INACTIVE"
DENY_SCREEN_BINDING = "DENY_SCREEN_BINDING"

SHORT_LEASE_TTL = timedelta(seconds=120)


class Topology(str, Enum):
    DIVIDED = "DIVIDED"          # 两侧均到位：两个私密信任区
    JOINED = "JOINED"            # 两侧均打开：单一公共区
    PARTIAL = "PARTIAL"          # 仅一侧到位：只有该侧是可信窄区
    UNKNOWN = "UNKNOWN"          # 运动中/证据缺失：不得断言任何私密分区


class ScreenKind(str, Enum):
    PRIVATE = "PRIVATE_SCREEN"
    SHARED = "SHARED_SCREEN"


# ---------------------------------------------------------------------------
# 证据：换屋范围（来自 caldesk 合法换屋回单）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RoomScopeEvidence:
    """一份当前有效的合法换屋回单所确认的房间范围。"""

    uid: str
    receipt_id: str
    room_name: str
    start: datetime


class RoomScopeRegistry:
    """按预约 UID 保存 *最新* 换屋回单范围；旧回单不再是当前证据。"""

    def __init__(self, scopes: list[RoomScopeEvidence] | None = None) -> None:
        self._by_uid: dict[str, RoomScopeEvidence] = {}
        for scope in scopes or []:
            self._by_uid[scope.uid] = scope

    def current(self, uid: str) -> RoomScopeEvidence | None:
        return self._by_uid.get(uid)

    def receipt_is_current(self, uid: str, receipt_id: str | None) -> bool:
        if not receipt_id:
            return True  # 未绑定换屋证据的合成节目不做此闸
        scope = self._by_uid.get(uid)
        return scope is not None and scope.receipt_id == receipt_id

    def to_dict(self) -> dict:
        return {uid: s.__dict__ | {"start": s.start.isoformat()}
                for uid, s in self._by_uid.items()}


# ---------------------------------------------------------------------------
# 实际隔断位置：回报流 → 分区决定 + 逐区分代
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PartitionReport:
    report_id: str
    at: datetime
    kind: str
    zone: str | None = None          # ZONE_NORTH / ZONE_SOUTH（侧别回报）
    source: str = "partition-controller"
    note: str = ""

    def to_dict(self) -> dict:
        return {"report_id": self.report_id, "at": self.at.isoformat(),
                "kind": self.kind, "zone": self.zone,
                "source": self.source, "note": self.note}


@dataclass(frozen=True)
class ZoneDecision:
    """某一时刻从实际回报采到的分区决定（输出端每次判定都快照一份）。"""

    at: datetime
    topology: Topology
    epoch: int                        # 全局拓扑世代（标签变化即推进）
    zone_generations: dict[str, int] # 逐区分代：该区到位事实被破坏才推进
    confirmed_zones: tuple[str, ...]
    unconfirmed_zones: tuple[str, ...]
    transit: bool

    @property
    def trusted_private_zones(self) -> frozenset[str]:
        """当前可签发/消费私密租约的分区。"""
        if self.topology is Topology.DIVIDED:
            return frozenset({ZONE_NORTH, ZONE_SOUTH})
        if self.topology is Topology.PARTIAL:
            return frozenset(self.confirmed_zones)
        return frozenset()

    def to_dict(self) -> dict:
        return {
            "at": self.at.isoformat(),
            "topology": self.topology.value,
            "epoch": self.epoch,
            "zone_generations": dict(self.zone_generations),
            "confirmed_zones": list(self.confirmed_zones),
            "unconfirmed_zones": list(self.unconfirmed_zones),
            "transit": self.transit,
            "trusted_private_zones": sorted(self.trusted_private_zones),
        }


class PartitionSiteState:
    """场地侧隔断实际位置状态机：只信回报，推导失败关闭的分区决定。"""

    def __init__(self, initial_reports: list[PartitionReport] | None = None,
                 layout: "ZoneLayout | None" = None) -> None:
        self.layout = layout or ZoneLayout.default()
        self.reports: list[PartitionReport] = []
        self.phase: dict[str, str] = {ZONE_NORTH: "UNKNOWN",
                                      ZONE_SOUTH: "UNKNOWN"}
        self.zone_generation: dict[str, int] = {ZONE_NORTH: 0,
                                                ZONE_SOUTH: 0}
        self.transit = False
        self.epoch = 0
        self._last_signature: tuple | None = None
        self.zone_log: list[ZoneDecision] = []
        for report in initial_reports or []:
            self.apply_report(report, record=False)
        self.decide((initial_reports[-1].at if initial_reports
                     else datetime.now()))

    def apply_report(self, report: PartitionReport,
                     record: bool = True) -> ZoneDecision:
        self.reports.append(report)
        if report.kind == REPORT_MOVING:
            self.transit = True
        elif report.kind == REPORT_FULLY_RETRACTED:
            self._set_phase(ZONE_NORTH, "OPEN")
            self._set_phase(ZONE_SOUTH, "OPEN")
            self.transit = False
        elif report.kind == REPORT_ZONE_IN_PLACE and report.zone:
            self._set_phase(report.zone, "IN_PLACE")
            self.transit = False  # 该侧段已到位；另一侧是否迟来由其相位表达
        elif report.kind == REPORT_ZONE_OPEN and report.zone:
            self._set_phase(report.zone, "OPEN")
        return self.decide(report.at, record=record)

    def _set_phase(self, zone: str, phase: str) -> None:
        if self.phase.get(zone) == phase:
            return
        old = self.phase.get(zone)
        self.phase[zone] = phase
        # 逐区分代在“新的到位信任建立”和“已到位事实被破坏”两个方向都
        # 推进：租约锚定签发时的世代；改回（到位→打开）后旧世代租约即
        # 陈旧。PARTIAL→DIVIDED 只是另一侧补到位，已确认侧相位不变、
        # 世代不推进，其短租约与节目承诺连续。
        if phase == "IN_PLACE" and old != "IN_PLACE":
            self.zone_generation[zone] += 1
        elif old == "IN_PLACE" and phase != "IN_PLACE":
            self.zone_generation[zone] += 1

    def _signature(self) -> tuple:
        return (self.transit, self.phase[ZONE_NORTH],
                self.phase[ZONE_SOUTH])

    def decide(self, now: datetime, record: bool = True) -> ZoneDecision:
        sig = self._signature()
        if sig != self._last_signature:
            self.epoch += 1
            self._last_signature = sig
        n_in = self.phase[ZONE_NORTH] == "IN_PLACE"
        s_in = self.phase[ZONE_SOUTH] == "IN_PLACE"
        if self.transit:
            topology = Topology.UNKNOWN
        elif n_in and s_in:
            topology = Topology.DIVIDED
        elif not n_in and not s_in and self.phase[ZONE_NORTH] == "OPEN" \
                and self.phase[ZONE_SOUTH] == "OPEN":
            topology = Topology.JOINED
        elif n_in or s_in:
            topology = Topology.PARTIAL
        else:
            topology = Topology.UNKNOWN
        confirmed = tuple(z for z, ok in
                          ((ZONE_NORTH, n_in), (ZONE_SOUTH, s_in)) if ok)
        unconfirmed = tuple(z for z in (ZONE_NORTH, ZONE_SOUTH)
                            if z not in confirmed)
        decision = ZoneDecision(
            at=now, topology=topology, epoch=self.epoch,
            zone_generations=dict(self.zone_generation),
            confirmed_zones=confirmed, unconfirmed_zones=unconfirmed,
            transit=self.transit)
        if record and (not self.zone_log
                       or self.zone_log[-1].epoch != decision.epoch
                       or self.zone_log[-1].zone_generations
                       != decision.zone_generations):
            self.zone_log.append(decision)
        return decision

    def is_zone_trusted(self, zone: str, now: datetime) -> bool:
        return zone in self.decide(now).trusted_private_zones


@dataclass(frozen=True)
class ZoneLayout:
    """分区 ↔ 物理房间/屏的固定对照（实际位置与投屏区一致性的锚）。"""

    room_of_zone: dict[str, str]
    zone_of_room: dict[str, str]

    @staticmethod
    def default() -> "ZoneLayout":
        room_of_zone = {ZONE_NORTH: "接待室A", ZONE_SOUTH: "接待室B",
                        ZONE_PUBLIC: "公共区"}
        return ZoneLayout(room_of_zone, {v: k for k, v in room_of_zone.items()})

    def zone_for_room(self, room_name: str) -> str | None:
        return self.zone_of_room.get(room_name)


# ---------------------------------------------------------------------------
# 屏、内容、本地输入、公共台账
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Screen:
    screen_id: str
    name: str
    kind: ScreenKind
    zone_id: str
    room_name: str


def default_screens() -> dict[str, Screen]:
    return {
        SCREEN_NORTH: Screen(SCREEN_NORTH, "北室私密屏", ScreenKind.PRIVATE,
                             ZONE_NORTH, "接待室A"),
        SCREEN_SOUTH: Screen(SCREEN_SOUTH, "南室私密屏", ScreenKind.PRIVATE,
                             ZONE_SOUTH, "接待室B"),
        SCREEN_SHARED: Screen(SCREEN_SHARED, "中心共用屏", ScreenKind.SHARED,
                              ZONE_PUBLIC, "公共区"),
    }


@dataclass(frozen=True)
class ContentItem:
    material_id: str
    title: str
    classification: str            # PRIVATE / PUBLIC
    origin_zone: str | None = None # 私密素材的来源分区
    description: str = ""

    def to_dict(self) -> dict:
        return {"material_id": self.material_id, "title": self.title,
                "classification": self.classification,
                "origin_zone": self.origin_zone,
                "description": self.description}


@dataclass
class LocalInputState:
    """某一侧投屏控制台当前的本地输入（隔离控制独立持有）。"""

    side: str                      # "north" / "south"
    input_id: str
    material_id: str | None
    source: str
    sampled_at: datetime

    def to_dict(self) -> dict:
        return {"side": self.side, "input_id": self.input_id,
                "material_id": self.material_id, "source": self.source,
                "sampled_at": self.sampled_at.isoformat()}


@dataclass(frozen=True)
class BroadcastEntry:
    """已播公共资料台账条目（只追加，不删除）。"""

    at: datetime
    screen_id: str
    material_id: str
    title: str
    caster_id: str
    entry_id: str

    def to_dict(self) -> dict:
        return {"entry_id": self.entry_id, "at": self.at.isoformat(),
                "screen_id": self.screen_id, "material_id": self.material_id,
                "title": self.title, "caster_id": self.caster_id}


# ---------------------------------------------------------------------------
# 门侧授权 / 投屏发布角色
# ---------------------------------------------------------------------------

@dataclass
class CasterGrant:
    """门侧授权 + 投屏发布角色合一的授权记录（绑分区、密级、时间窗）。"""

    grant_id: str
    caster_id: str
    display_name: str
    zones: frozenset[str]
    classes: frozenset[str]
    granted_at: datetime
    expires_at: datetime | None
    room_name: str | None = None
    active: bool = True
    revoked_at: datetime | None = None
    revoke_reason: str = ""

    def is_active_at(self, now: datetime) -> bool:
        if not self.active or self.revoked_at is not None:
            return False
        if self.granted_at > now:
            return False
        if self.expires_at is not None and self.expires_at <= now:
            return False
        return True

    def revoke(self, at: datetime, reason: str) -> None:
        self.active = False
        self.revoked_at = at
        self.revoke_reason = reason

    def to_dict(self) -> dict:
        return {
            "grant_id": self.grant_id, "caster_id": self.caster_id,
            "display_name": self.display_name,
            "zones": sorted(self.zones), "classes": sorted(self.classes),
            "granted_at": self.granted_at.isoformat(),
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "room_name": self.room_name, "active": self.active,
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
            "revoke_reason": self.revoke_reason,
        }


class AuthorizationRegistry:
    def __init__(self, grants: list[CasterGrant] | None = None) -> None:
        self.grants: dict[str, CasterGrant] = {g.grant_id: g for g in (grants or [])}

    def add(self, grant: CasterGrant) -> CasterGrant:
        self.grants[grant.grant_id] = grant
        return grant

    def for_caster(self, caster_id: str) -> CasterGrant | None:
        for grant in self.grants.values():
            if grant.caster_id == caster_id:
                return grant
        return None

    def revoke_caster(self, caster_id: str, at: datetime,
                      reason: str) -> CasterGrant | None:
        grant = self.for_caster(caster_id)
        if grant is None:
            return None
        grant.revoke(at, reason)
        return grant

    def to_dict(self) -> dict:
        return {gid: g.to_dict() for gid, g in self.grants.items()}


# ---------------------------------------------------------------------------
# 信任分区短时显示租约（题面所说的“使用保证”）
# ---------------------------------------------------------------------------

@dataclass
class DisplayLease:
    lease_id: str
    zone_id: str
    screen_id: str
    content_class: str
    caster_id: str
    program_id: str
    zone_generation: int
    topology_epoch: int
    issued_at: datetime
    expires_at: datetime
    ttl_seconds: int
    room_name: str | None = None
    scope_uid: str | None = None
    scope_receipt_id: str | None = None
    status: str = "ACTIVE"          # ACTIVE / EXPIRED / REVOKED / STALE
    renewals: int = 0
    replaced_by: str | None = None

    def is_valid_at(self, now: datetime) -> bool:
        return (self.status == "ACTIVE"
                and self.issued_at <= now < self.expires_at)

    def remaining_seconds(self, now: datetime) -> int:
        return max(0, int((self.expires_at - now).total_seconds()))

    def to_dict(self) -> dict:
        return {
            "lease_id": self.lease_id, "zone_id": self.zone_id,
            "screen_id": self.screen_id, "content_class": self.content_class,
            "caster_id": self.caster_id, "program_id": self.program_id,
            "zone_generation": self.zone_generation,
            "topology_epoch": self.topology_epoch,
            "issued_at": self.issued_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "ttl_seconds": self.ttl_seconds,
            "room_name": self.room_name, "scope_uid": self.scope_uid,
            "scope_receipt_id": self.scope_receipt_id,
            "status": self.status, "renewals": self.renewals,
            "replaced_by": self.replaced_by,
        }


@dataclass
class LeaseDecision:
    ok: bool
    lease: DisplayLease | None = None
    reason_code: str = OK
    detail: str = ""

    def to_dict(self) -> dict:
        return {"ok": self.ok,
                "lease": self.lease.to_dict() if self.lease else None,
                "reason_code": self.reason_code, "detail": self.detail}


class TrustLeaseAuthority:
    """场地侧租期权威：只从“已确认分区 + 有效角色 + 当前换屋范围”签短约。"""

    def __init__(self, site: PartitionSiteState,
                 authorizations: AuthorizationRegistry,
                 screens: dict[str, Screen],
                 scopes: RoomScopeRegistry | None = None,
                 ttl: timedelta = SHORT_LEASE_TTL) -> None:
        self.site = site
        self.authz = authorizations
        self.screens = screens
        self.scopes = scopes or RoomScopeRegistry()
        self.ttl = ttl
        self.leases: dict[str, DisplayLease] = {}
        self._seq = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:03d}"

    def issue(self, now: datetime, *, zone_id: str, screen_id: str,
              content_class: str, caster_id: str, program_id: str,
              scope_uid: str | None = None) -> LeaseDecision:
        screen = self.screens.get(screen_id)
        if screen is None or screen.zone_id != zone_id:
            return LeaseDecision(False, reason_code=DENY_SCREEN_BINDING,
                                 detail=f"屏 {screen_id} 未锚定分区 {zone_id}")
        if content_class == PRIVATE:
            decision = self.site.decide(now)
            if zone_id not in decision.trusted_private_zones:
                code = (BLOCK_NO_PRIVATE_ZONE
                        if decision.topology is Topology.JOINED
                        else BLOCK_PARTITION_UNCONFIRMED)
                return LeaseDecision(
                    False, reason_code=code,
                    detail=(f"当前分区决定 {decision.topology.value}，"
                            f"{zone_id} 不是已确认私密区，不签私密显示租约"))
            grant = self.authz.for_caster(caster_id)
            if grant is None or not grant.is_active_at(now):
                return LeaseDecision(False, reason_code=DENY_GRANT_INACTIVE,
                                     detail=f"投屏人 {caster_id} 无有效发布授权")
            if zone_id not in grant.zones or PRIVATE not in grant.classes:
                return LeaseDecision(False, reason_code=BLOCK_GRANT_SCOPE,
                                     detail=f"授权范围不含 {zone_id}/PRIVATE")
            scope = self.scopes.current(scope_uid) if scope_uid else None
            room_name = screen.room_name
            receipt_id = scope.receipt_id if scope else None
            if scope is not None and scope.room_name != screen.room_name:
                return LeaseDecision(
                    False, reason_code=BLOCK_SCOPE_SUPERSEDED,
                    detail=(f"最新换屋回单 {scope.receipt_id} 确认房间 "
                            f"{scope.room_name}，与屏所在 {screen.room_name} 不一致"))
            self._seq += 1
            lease_id = f"L-{zone_id.split('-')[-1][0].upper()}{self._seq:03d}"
            lease = DisplayLease(
                lease_id=lease_id, zone_id=zone_id, screen_id=screen_id,
                content_class=content_class, caster_id=caster_id,
                program_id=program_id,
                zone_generation=decision.zone_generations[zone_id],
                topology_epoch=decision.epoch, issued_at=now,
                expires_at=now + self.ttl, ttl_seconds=int(self.ttl.total_seconds()),
                room_name=room_name, scope_uid=scope_uid,
                scope_receipt_id=receipt_id)
            self.leases[lease_id] = lease
            return LeaseDecision(True, lease=lease,
                                 detail=f"签发短时显示租约 {lease_id}")
        # 公共素材不消费私密租约；这里仍登记一个公共租约便于统一留痕
        grant = self.authz.for_caster(caster_id)
        if grant is None or not grant.is_active_at(now):
            return LeaseDecision(False, reason_code=DENY_GRANT_INACTIVE,
                                 detail=f"投屏人 {caster_id} 无有效发布授权")
        if zone_id not in grant.zones or PUBLIC not in grant.classes:
            return LeaseDecision(False, reason_code=BLOCK_GRANT_SCOPE,
                                 detail=f"授权范围不含 {zone_id}/PUBLIC")
        zd = self.site.decide(now)
        self._seq += 1
        lease_id = f"LP{self._seq:03d}"
        lease = DisplayLease(
            lease_id=lease_id, zone_id=zone_id, screen_id=screen_id,
            content_class=PUBLIC, caster_id=caster_id, program_id=program_id,
            zone_generation=zd.zone_generations.get(zone_id, 0),
            topology_epoch=zd.epoch, issued_at=now,
            expires_at=now + self.ttl, ttl_seconds=int(self.ttl.total_seconds()),
            room_name=screen.room_name)
        self.leases[lease_id] = lease
        return LeaseDecision(True, lease=lease, detail=f"签发公共显示租约 {lease_id}")

    def renew(self, lease_id: str, now: datetime) -> LeaseDecision:
        """续期：重新采分区、角色、换屋范围；任一事实破坏即拒并标 STALE。"""
        lease = self.leases.get(lease_id)
        if lease is None:
            return LeaseDecision(False, reason_code=BLOCK_LEASE_MISSING,
                                 detail=f"租约 {lease_id} 不存在")
        if lease.status != "ACTIVE":
            return LeaseDecision(False, reason_code=BLOCK_LEASE_REVOKED,
                                 detail=f"租约状态 {lease.status}，不可续期")
        if now >= lease.expires_at:
            lease.status = "EXPIRED"
            return LeaseDecision(False, reason_code=BLOCK_LEASE_EXPIRED,
                                 detail="租约已过有效期，需重新申请")
        decision = self.site.decide(now)
        if lease.content_class == PRIVATE:
            if lease.zone_id not in decision.trusted_private_zones:
                lease.status = "STALE"
                return LeaseDecision(False, reason_code=BLOCK_STALE_GENERATION,
                                     detail="分区已不再确认该区，租约随世代失效")
            if decision.zone_generations[lease.zone_id] != lease.zone_generation \
                    or decision.epoch != lease.topology_epoch:
                # 续期发生在拓扑扩面（如另一侧补到位）之后时，以当前世代
                # 重新锚定；若只是逐区分代被破坏（改回），则拒绝。
                if decision.zone_generations[lease.zone_id] != lease.zone_generation:
                    lease.status = "STALE"
                    return LeaseDecision(False, reason_code=BLOCK_STALE_GENERATION,
                                         detail="该分区到位世代已推进（隔断改回）")
                lease.topology_epoch = decision.epoch
            grant = self.authz.for_caster(lease.caster_id)
            if grant is None or not grant.is_active_at(now):
                lease.status = "REVOKED"
                return LeaseDecision(False, reason_code=BLOCK_NO_ROLE,
                                     detail="投屏授权已失效/被撤，租约不可续")
            if lease.scope_uid and not self.scopes.receipt_is_current(
                    lease.scope_uid, lease.scope_receipt_id):
                lease.status = "STALE"
                return LeaseDecision(False, reason_code=BLOCK_SCOPE_SUPERSEDED,
                                     detail="换屋回单已被更新的合法回单取代")
        lease.expires_at = now + self.ttl
        lease.renewals += 1
        return LeaseDecision(True, lease=lease,
                             detail=f"续期 {lease_id}，第 {lease.renewals} 次")

    def mark_dead(self, now: datetime) -> list[DisplayLease]:
        """把过期/世代不符的在途租约标记掉（输出端对账时调用）。"""
        dead: list[DisplayLease] = []
        decision = self.site.decide(now)
        for lease in self.leases.values():
            if lease.status != "ACTIVE":
                continue
            if now >= lease.expires_at:
                lease.status = "EXPIRED"
                dead.append(lease)
            elif lease.content_class == PRIVATE and (
                    lease.zone_id not in decision.trusted_private_zones
                    or decision.zone_generations[lease.zone_id] != lease.zone_generation):
                lease.status = "STALE"
                dead.append(lease)
        return dead


# ---------------------------------------------------------------------------
# 切屏请求与判定输出
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CastRequest:
    request_id: str
    at: datetime
    screen_id: str
    caster_id: str
    material_id: str
    lease_id: str | None = None
    client_zone_generation: int | None = None  # 客户端每次切屏采到的分区世代
    client_epoch: int | None = None             # 客户端采到的全局拓扑世代
    switch_seq: int = 0
    channel: str = "screen-switch"              # screen-switch / auto-retry


@dataclass
class CastDecision:
    request_id: str
    at: datetime
    allowed: bool
    action: str                 # RENDER / BLOCK
    reason_code: str
    reason: str
    screen_id: str
    material_id: str
    classification: str
    zone: ZoneDecision
    lease_id: str | None
    caster_id: str
    output_instruction: str
    rendered_title: str | None = None
    lease_evidence: dict | None = None

    def to_dict(self) -> dict:
        return {
            "request_id": self.request_id, "at": self.at.isoformat(),
            "allowed": self.allowed, "action": self.action,
            "reason_code": self.reason_code, "reason": self.reason,
            "screen_id": self.screen_id, "material_id": self.material_id,
            "classification": self.classification,
            "zone": self.zone.to_dict(), "lease_id": self.lease_id,
            "caster_id": self.caster_id,
            "output_instruction": self.output_instruction,
            "rendered_title": self.rendered_title,
            "lease_evidence": self.lease_evidence,
        }


@dataclass
class ScreenFrame:
    """一块屏在某时刻的真实输出状态（图形与台账都从它取）。"""

    screen_id: str
    at: datetime
    mode: str                   # PRIVATE / PUBLIC / SAFE / IDLE
    material_id: str | None
    title: str
    decision_id: str
    lease_id: str | None = None
    caster_id: str | None = None
    note: str = ""

    def to_dict(self) -> dict:
        return {"screen_id": self.screen_id, "at": self.at.isoformat(),
                "mode": self.mode, "material_id": self.material_id,
                "title": self.title, "decision_id": self.decision_id,
                "lease_id": self.lease_id, "caster_id": self.caster_id,
                "note": self.note}


@dataclass
class SafetySwitch:
    """拓扑/授权变化迫使输出端切到安全画面的记录。"""

    at: datetime
    screen_id: str
    reason_code: str
    reason: str
    previous_material: str | None
    decision_id: str

    def to_dict(self) -> dict:
        return {"at": self.at.isoformat(), "screen_id": self.screen_id,
                "reason_code": self.reason_code, "reason": self.reason,
                "previous_material": self.previous_material,
                "decision_id": self.decision_id}


@dataclass
class ProgramCommitment:
    """对仍有效节目的播出承诺：租约链不断、分区事实不变就持续兑现。"""

    commitment_id: str
    program_id: str
    material_id: str
    zone_id: str
    screen_id: str
    caster_id: str
    committed_at: datetime
    status: str = "ACTIVE"       # ACTIVE / FULFILLED / RELEASED
    release_reason: str = ""

    def to_dict(self) -> dict:
        return {"commitment_id": self.commitment_id,
                "program_id": self.program_id,
                "material_id": self.material_id, "zone_id": self.zone_id,
                "screen_id": self.screen_id, "caster_id": self.caster_id,
                "committed_at": self.committed_at.isoformat(),
                "status": self.status, "release_reason": self.release_reason}


class ScreenIsolationController:
    """独立的投屏隔离控制：两边本地输入、发布角色、公共台账都归它持有。

    它不相信调用方口头声明的分区，而是在 *每次* 切屏/发布时向
    :class:`PartitionSiteState` 采当前分区决定，并逐条校验租约与授权。
    """

    SAFE_TEXT = "安全输出：分区状态未确认 / 私密信号已撤"

    def __init__(self, site: PartitionSiteState,
                 authorizations: AuthorizationRegistry,
                 lease_authority: TrustLeaseAuthority,
                 contents: dict[str, ContentItem] | None = None,
                 screens: dict[str, Screen] | None = None) -> None:
        self.site = site
        self.authz = authorizations
        self.leases = lease_authority
        self.screens = screens or default_screens()
        self.contents = contents or {}
        # 两边目前的本地输入
        self.local_inputs: dict[str, LocalInputState] = {}
        # 已播公共资料台账（只追加）
        self.public_ledger: list[BroadcastEntry] = []
        self._ledger_seq = 0
        # 判定轨迹与输出状态
        self.decisions: list[CastDecision] = []
        self.safety_switches: list[SafetySwitch] = []
        self.commitments: dict[str, ProgramCommitment] = {}
        self.frames: dict[str, ScreenFrame] = {
            sid: ScreenFrame(screen_id=sid, at=datetime.min, mode="IDLE",
                             material_id=None, title="待机", decision_id="-")
            for sid in self.screens}
        self._decision_seq = 0

    # -- 输入与资料 -------------------------------------------------------
    def register_content(self, item: ContentItem) -> None:
        self.contents[item.material_id] = item

    def set_local_input(self, side: str, item: LocalInputState) -> None:
        self.local_inputs[side] = item

    def public_materials_broadcast(self) -> list[str]:
        return sorted({e.material_id for e in self.public_ledger})

    def snapshot_frames(self) -> dict[str, ScreenFrame]:
        """返回各屏当前真实输出状态（图形模拟逐帧取这个）。"""
        return dict(self.frames)

    # -- 主判定 -----------------------------------------------------------
    def route(self, request: CastRequest) -> CastDecision:
        self._decision_seq += 1
        decision_id = f"D-{self._decision_seq:04d}"
        now = request.at
        zone = self.site.decide(now)
        screen = self.screens.get(request.screen_id)
        content = self.contents.get(request.material_id)

        def deny(code: str, reason: str,
                 instruction: str | None = None) -> CastDecision:
            d = CastDecision(
                request_id=request.request_id, at=now, allowed=False,
                action="BLOCK", reason_code=code, reason=reason,
                screen_id=request.screen_id, material_id=request.material_id,
                classification=content.classification if content else "UNKNOWN",
                zone=zone, lease_id=request.lease_id,
                caster_id=request.caster_id,
                output_instruction=instruction or f"OUTPUT:HOLD@{request.screen_id}（拒绝本次请求，维持当前画面）")
            self.decisions.append(d)
            return d

        if screen is None:
            return deny(BLOCK_LEASE_BINDING, f"未知屏 {request.screen_id}")
        if content is None:
            return deny(BLOCK_LEASE_BINDING, f"未知素材 {request.material_id}")

        # 最高优先级的硬不变量：私密内容任何情况下都不得进共用屏，
        # 先于角色/租约判定，保证“位置不确定也绝不送共用屏”留下专用证据。
        if content.classification == PRIVATE and screen.kind is ScreenKind.SHARED:
            return deny(
                BLOCK_PRIVATE_TO_SHARED,
                f"私密素材 {content.material_id} 禁止送往共用屏 "
                f"{screen.screen_id}（与分区/授权状态无关的硬封禁）",
                instruction=f"OUTPUT:SAFE@{screen.screen_id}（共用屏只保留公共信号）")

        grant = self.authz.for_caster(request.caster_id)
        if grant is None:
            return deny(BLOCK_NO_ROLE,
                        f"投屏人 {request.caster_id} 没有发布角色/门侧授权记录")
        if grant.revoked_at is not None or not grant.active:
            return deny(BLOCK_NO_ROLE,
                        f"投屏人 {request.caster_id} 的发布角色已被撤下"
                        f"（{grant.revoke_reason or '撤权'}）；分区决定不变但授权结束")
        if grant.granted_at > now:
            return deny(BLOCK_GRANT_EXPIRED,
                        f"授权 {grant.grant_id} 尚未生效（{grant.granted_at:%H:%M} 起）")
        if grant.expires_at is not None and grant.expires_at <= now:
            return deny(BLOCK_GRANT_EXPIRED,
                        f"投屏人 {request.caster_id} 的授权于 "
                        f"{grant.expires_at:%Y-%m-%d %H:%M} 自然到期，"
                        "较早授权按有效期自然结束")
        if screen.zone_id not in grant.zones:
            return deny(BLOCK_GRANT_SCOPE,
                        f"发布角色范围 {sorted(grant.zones)} 不含屏分区 "
                        f"{screen.zone_id}（门侧授权与投屏区不一致）")
        if content.classification not in grant.classes:
            return deny(BLOCK_GRANT_SCOPE,
                        f"角色 {request.caster_id} 无权发布 "
                        f"{content.classification} 类素材")

        # 客户端切屏时采到的分区世代若已陈旧，直接按陈旧请求封禁
        if request.client_zone_generation is not None and \
                request.client_zone_generation != zone.zone_generations.get(
                    screen.zone_id, 0):
            return deny(BLOCK_STALE_GENERATION,
                        f"客户端切屏采样世代 {request.client_zone_generation} "
                        f"落后于当前 {zone.zone_generations.get(screen.zone_id)}"
                        "（分区可能已改回，需重新采区再请求）",
                        instruction=f"OUTPUT:SAFE@{screen.screen_id}（丢弃陈旧切屏）")

        if content.classification == PRIVATE:
            return self._route_private(request, decision_id, now, zone,
                                       screen, content, grant, deny)
        return self._route_public(request, decision_id, now, zone, screen,
                                  content, grant)

    def _route_private(self, request, decision_id, now, zone, screen,
                       content, grant, deny) -> CastDecision:
        # 1) 私密素材绝不能上共用屏——任何分区状态下都是硬禁
        if screen.kind is ScreenKind.SHARED:
            return deny(
                BLOCK_PRIVATE_TO_SHARED,
                f"私密素材 {content.material_id} 禁止送往共用屏 "
                f"{screen.screen_id}（位置/分区不确定时更不允许）",
                instruction=f"OUTPUT:SAFE@{screen.screen_id}（共用屏只保留公共信号）")
        # 2) 来源分区必须与屏锚定分区一致（防串区）
        if content.origin_zone and content.origin_zone != screen.zone_id:
            return deny(
                BLOCK_CROSS_ZONE,
                f"素材来源 {content.origin_zone} 与屏所在分区 "
                f"{screen.zone_id} 不一致，禁止跨区投屏")
        # 3) 屏所在分区必须是当前已确认的可信私密区
        if screen.zone_id not in zone.trusted_private_zones:
            code = (BLOCK_NO_PRIVATE_ZONE
                    if zone.topology is Topology.JOINED
                    else BLOCK_PARTITION_UNCONFIRMED)
            return deny(
                code,
                f"隔断分区决定为 {zone.topology.value}，"
                f"{screen.zone_id} 尚未确认到位，私密投屏封禁")
        # 4) 必须持有有效短租约，且租约与屏/分区/角色/世代/换屋范围全绑定
        lease = self.leases.leases.get(request.lease_id) if request.lease_id else None
        if lease is None:
            return deny(BLOCK_LEASE_MISSING,
                        "私密投屏必须持有场地侧签发的有效短时显示租约")
        if lease.status != "ACTIVE":
            code = {"EXPIRED": BLOCK_LEASE_EXPIRED,
                    "REVOKED": BLOCK_LEASE_REVOKED,
                    "STALE": BLOCK_STALE_GENERATION}.get(lease.status,
                                                        BLOCK_LEASE_REVOKED)
            return deny(code, f"租约 {lease.lease_id} 状态为 {lease.status}")
        if not lease.is_valid_at(now):
            lease.status = "EXPIRED"
            return deny(BLOCK_LEASE_EXPIRED,
                        f"租约 {lease.lease_id} 已于 {lease.expires_at:%H:%M:%S} 到期")
        binding = (lease.screen_id == screen.screen_id
                   and lease.zone_id == screen.zone_id
                   and lease.caster_id == request.caster_id
                   and lease.content_class == PRIVATE)
        if not binding:
            return deny(BLOCK_LEASE_BINDING,
                        f"租约 {lease.lease_id} 绑定 "
                        f"({lease.zone_id}/{lease.screen_id}/{lease.caster_id}) "
                        f"与本次请求 ({screen.zone_id}/{screen.screen_id}/"
                        f"{request.caster_id}) 不符")
        if lease.zone_generation != zone.zone_generations[screen.zone_id] \
                or lease.topology_epoch != zone.epoch:
            lease.status = "STALE"
            return deny(
                BLOCK_STALE_GENERATION,
                f"租约 {lease.lease_id} 锚定世代 gen={lease.zone_generation}/"
                f"epoch={lease.topology_epoch}，当前 gen="
                f"{zone.zone_generations[screen.zone_id]}/epoch={zone.epoch}；"
                "隔断改回后的陈旧请求必须丢弃并重新申请",
                instruction=f"OUTPUT:SAFE@{screen.screen_id}（旧租约世代失效）")
        if lease.scope_uid and not self.leases.scopes.receipt_is_current(
                lease.scope_uid, lease.scope_receipt_id):
            lease.status = "STALE"
            return deny(BLOCK_SCOPE_SUPERSEDED,
                        "租约绑定的换屋回单已被更新的合法回单缩窄/取代")

        return self._render(request, decision_id, now, zone, screen, content,
                            lease=lease, grant=grant)

    def _route_public(self, request, decision_id, now, zone, screen,
                      content, grant) -> CastDecision:
        # 公共素材在任何分区状态都允许（包括隔断运动中）——这是安全输出底座
        lease = None
        if request.lease_id:
            lease = self.leases.leases.get(request.lease_id)
            if lease is not None and not lease.is_valid_at(now):
                decision = CastDecision(
                    request_id=request.request_id, at=now, allowed=False,
                    action="BLOCK", reason_code=BLOCK_LEASE_EXPIRED,
                    reason=f"公共租约 {lease.lease_id} 已过期",
                    screen_id=screen.screen_id, material_id=content.material_id,
                    classification=PUBLIC, zone=zone,
                    lease_id=request.lease_id, caster_id=request.caster_id,
                    output_instruction=f"OUTPUT:HOLD@{screen.screen_id}")
                self.decisions.append(decision)
                return decision
        return self._render(request, decision_id, now, zone, screen, content,
                            lease=lease, grant=grant, record_ledger=True)

    def _render(self, request, decision_id, now, zone, screen, content,
                lease, grant, record_ledger: bool = False) -> CastDecision:
        evidence = None
        if lease is not None:
            evidence = {
                "lease_id": lease.lease_id,
                "lease_expires_at": lease.expires_at.isoformat(),
                "zone_generation": lease.zone_generation,
                "topology_epoch": lease.topology_epoch,
                "scope_receipt_id": lease.scope_receipt_id,
                "grant_id": grant.grant_id,
            }
        decision = CastDecision(
            request_id=request.request_id, at=now, allowed=True,
            action="RENDER", reason_code=OK,
            reason=(f"分区 {zone.topology.value}（epoch={zone.epoch}）与授权、"
                    + ("显示租约、" if lease is not None else "")
                    + "屏绑定全部一致，允许输出"),
            screen_id=screen.screen_id, material_id=content.material_id,
            classification=content.classification, zone=zone,
            lease_id=lease.lease_id if lease else None,
            caster_id=request.caster_id,
            output_instruction=(f"OUTPUT:RENDER@{screen.screen_id}:"
                                f"{content.material_id}"),
            rendered_title=content.title, lease_evidence=evidence)
        self.decisions.append(decision)
        self.frames[screen.screen_id] = ScreenFrame(
            screen_id=screen.screen_id, at=now,
            mode=content.classification, material_id=content.material_id,
            title=content.title, decision_id=decision_id,
            lease_id=lease.lease_id if lease else None,
            caster_id=request.caster_id,
            note=f"{content.classification} 获准显示")
        if record_ledger or content.classification == PUBLIC:
            self._ledger_seq += 1
            entry = BroadcastEntry(
                at=now, screen_id=screen.screen_id,
                material_id=content.material_id, title=content.title,
                caster_id=request.caster_id,
                entry_id=f"BC-{self._ledger_seq:03d}")
            self.public_ledger.append(entry)
        return decision

    # -- 拓扑/授权变化后的输出对账：主动切安全输出，释放死掉的承诺 ----------
    def reconcile(self, now: datetime, reason: str) -> list[SafetySwitch]:
        """检查所有正在显示私密内容的屏；证据失效即切安全画面。"""
        switches: list[SafetySwitch] = []
        self.leases.mark_dead(now)
        zone = self.site.decide(now)
        for sid, frame in list(self.frames.items()):
            if frame.mode != PRIVATE:
                continue
            lease = self.leases.leases.get(frame.lease_id) if frame.lease_id else None
            grant = self.authz.for_caster(frame.caster_id) if frame.caster_id else None
            code = None
            detail = ""
            if grant is None:
                code, detail = BLOCK_NO_ROLE, "投屏角色不存在"
            elif grant.revoked_at is not None or not grant.active:
                code, detail = BLOCK_NO_ROLE, "投屏授权已撤"
            elif grant.expires_at is not None and grant.expires_at <= now:
                code, detail = BLOCK_GRANT_EXPIRED, "投屏授权已自然到期"
            elif lease is None or lease.status != "ACTIVE" or not lease.is_valid_at(now):
                code, detail = BLOCK_LEASE_EXPIRED, "显示租约失效"
            elif lease.zone_generation != zone.zone_generations.get(
                    self.screens[sid].zone_id, lease.zone_generation) \
                    or self.screens[sid].zone_id not in zone.trusted_private_zones:
                code, detail = BLOCK_STALE_GENERATION, "隔断分区已变化（改回/未确认）"
            if code is None:
                continue
            self._decision_seq += 1
            decision_id = f"D-{self._decision_seq:04d}"
            switch = SafetySwitch(
                at=now, screen_id=sid, reason_code=code, reason=detail,
                previous_material=frame.material_id, decision_id=decision_id)
            self.safety_switches.append(switch)
            switches.append(switch)
            self.frames[sid] = ScreenFrame(
                screen_id=sid, at=now, mode="SAFE", material_id=None,
                title=self.SAFE_TEXT, decision_id=decision_id,
                lease_id=None, caster_id=frame.caster_id,
                note=f"因 {reason} 切安全输出：{detail}")
            for commitment in self.commitments.values():
                if commitment.screen_id == sid and commitment.status == "ACTIVE":
                    commitment.status = "RELEASED"
                    commitment.release_reason = f"{reason}: {detail}"
        return switches

    def commit_program(self, commitment_id: str, program_id: str,
                       material_id: str, zone_id: str, screen_id: str,
                       caster_id: str, at: datetime) -> ProgramCommitment:
        commitment = ProgramCommitment(
            commitment_id=commitment_id, program_id=program_id,
            material_id=material_id, zone_id=zone_id, screen_id=screen_id,
            caster_id=caster_id, committed_at=at)
        self.commitments[commitment_id] = commitment
        return commitment

    # -- 不变量自检（模拟与测试共用） --------------------------------------
    def verify_invariants(self) -> list[str]:
        """返回违规描述列表；空列表表示三条核心不变量全部成立。"""
        errors: list[str] = []
        for d in self.decisions:
            if d.allowed and d.classification == PRIVATE:
                screen = self.screens[d.screen_id]
                if screen.kind is ScreenKind.SHARED:
                    errors.append(f"{d.request_id}: 私密内容获准上共用屏")
                if d.zone.topology not in (Topology.DIVIDED, Topology.PARTIAL):
                    errors.append(
                        f"{d.request_id}: 分区 {d.zone.topology.value} 下获准私密显示")
                if not d.lease_id or d.reason_code != OK:
                    errors.append(f"{d.request_id}: 私密获准但缺有效租约证据")
                if d.zone.to_dict()["trusted_private_zones"] and \
                        screen.zone_id not in d.zone.trusted_private_zones:
                    errors.append(f"{d.request_id}: 私密显示所在分区未被信任")
        for sid, frame in self.frames.items():
            if frame.mode == PRIVATE and self.screens[sid].kind is ScreenKind.SHARED:
                errors.append(f"屏 {sid} 终态仍在显示私密内容")
        # 公共台账只含 PUBLIC
        for entry in self.public_ledger:
            item = self.contents.get(entry.material_id)
            if item is None or item.classification != PUBLIC:
                errors.append(f"公共台账混入非公共素材 {entry.material_id}")
        return errors

    def trace_dict(self) -> dict:
        return {
            "decisions": [d.to_dict() for d in self.decisions],
            "safety_switches": [s.to_dict() for s in self.safety_switches],
            "public_ledger": [e.to_dict() for e in self.public_ledger],
            "commitments": [c.to_dict() for c in self.commitments.values()],
            "local_inputs": {k: v.to_dict() for k, v in self.local_inputs.items()},
            "frames": {sid: f.to_dict() for sid, f in self.frames.items()},
        }
