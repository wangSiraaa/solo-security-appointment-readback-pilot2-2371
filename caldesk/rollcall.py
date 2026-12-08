"""匿名消防演练清点：版本化签署范围、权限审核与分区封账。

本模块把题面中的“演练清点封账”落成可执行的状态机，并明确选择
**有限范围的阶段结论（zone-scoped stage seal）** 作为封账路线：

1. 签署范围只能由“已经确认真实迁入的房位 + 演练阶段”生成，范围本身带版本；
2. 签发时重新核验负责人在签署时刻对该区域的实际权限，发布时再核验发布岗；
3. 复点材料、范围摘要、结论计数和签名组成防篡改证书；
4. 外部联络席只能按其授权区域读取**聚合结论**，拿不到任何个人签到记录；
5. 异议可挂起已外发结论，审核后可恢复或撤销；未发布版本可直接撤销；
6. 房位迁移导致放置版本变化后，旧结论仍可授权回查，但不再是本轮有效封账，
   必须在新房位重新复点并签发新版本；
7. 多区结论不相容（覆盖重叠、缺区、挂起、过期等）时，集中全区声明会被拒绝；
   已合规的区域结论不受影响，仍可独立验证。

旧版结论的可信度规则是：**签名与当时权限证明永远可验；是否可作为本轮封账，
取决于其范围/放置版本是否仍是当前版本且状态为 PUBLISHED。**
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Iterable

from .time_utils import UTC, as_utc, now_utc

DEFAULT_KEY_ID = "caldesk-rollcall-v1"
DEFAULT_SIGNING_KEY = b"caldesk-rollcall-audit-dev-key"


# ---------------------------------------------------------------------------
# 基础错误、枚举与规范哈希
# ---------------------------------------------------------------------------


class RollcallError(Exception):
    """清点封账领域的基础错误。"""


class AuthorizationError(RollcallError):
    """当事人在操作时刻不具备对应区域/岗位权限。"""


class ScopeError(RollcallError):
    """签署范围与已确认房位/演练阶段不一致。"""


class MaterialError(RollcallError):
    """复点材料缺失、计数不一致或哈希不可验。"""


class SealStateError(RollcallError):
    """结论当前状态不允许 requested 操作。"""


class CompatibilityError(RollcallError):
    """各区结论不相容，不能形成覆盖全集的声明。"""


class RecontactLimitError(RollcallError):
    """同一条晚到换房消息已经使用过唯一一次重新联系。"""


class Role(str, Enum):
    LEAD = "ROLLCALL_LEAD"            # 清点负责人
    PUBLISHER = "CONCLUSION_PUBLISHER"  # 结论发布岗
    AUDITOR = "INDEPENDENT_AUDITOR"    # 独立审核服务
    LIAISON = "EXTERNAL_LIAISON"       # 外部联络席


class ConclusionStatus(str, Enum):
    SIGNED = "SIGNED"            # 已签发，尚待外发
    PUBLISHED = "PUBLISHED"      # 已外发，即当前可验证的封账
    SUSPENDED = "SUSPENDED"      # 异议挂起
    REVOKED = "REVOKED"          # 撤销
    SUPERSEDED = "SUPERSEDED"    # 被新房位/新一轮版本替代


class ObjectionStatus(str, Enum):
    OPEN = "OPEN"
    UPHELD = "UPHELD"
    REJECTED = "REJECTED"


def _canonical_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return as_utc(value).isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=lambda item: str(item))
    if hasattr(value, "__dataclass_fields__"):
        return asdict(value)
    raise TypeError(f"不可规范序列化的类型: {type(value)!r}")


def canonical_json(value: Any) -> str:
    """稳定 JSON：键排序、UTC 时间、枚举取 value，供哈希和公开清单使用。"""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=_canonical_default)


def hash_object(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def hmac_sign(key: bytes, message: str) -> str:
    return hmac.new(key, message.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _overlaps(start_a: datetime, end_a: datetime,
              start_b: datetime, end_b: datetime) -> bool:
    return start_a < end_b and start_b < end_a


# ---------------------------------------------------------------------------
# 已确认房位与版本化放置清单
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Placement:
    """一个演练场次在某区域的**已确认**房位占用；不含任何人员字段。"""

    session_key: str
    zone_id: str
    start: datetime
    end: datetime
    revision: int = 1

    def __post_init__(self) -> None:
        if not self.session_key or not self.zone_id:
            raise ScopeError("Placement 必须包含 session_key 与 zone_id")
        if self.end <= self.start:
            raise ScopeError(f"房位时段非法: {self.session_key}")


@dataclass(frozen=True)
class PlacementManifest:
    """某轮/某演练阶段全部已迁入房位的不可变版本。"""

    round_id: str
    stage_id: str
    placements: tuple[Placement, ...]
    observed_at: datetime
    digest: str

    @classmethod
    def create(cls, round_id: str, stage_id: str,
               placements: Iterable[Placement],
               observed_at: datetime) -> "PlacementManifest":
        items = tuple(sorted(
            placements, key=lambda p: (p.zone_id, p.start, p.session_key)))
        if not items:
            raise ScopeError("没有任何已确认房位，不能生成清点范围")

        session_zones: dict[str, str] = {}
        for placement in items:
            previous_zone = session_zones.get(placement.session_key)
            if previous_zone is not None and previous_zone != placement.zone_id:
                raise ScopeError(
                    f"同一场次 {placement.session_key} 被放到两个区域: "
                    f"{previous_zone} / {placement.zone_id}")
            session_zones[placement.session_key] = placement.zone_id

        for zone_id in sorted({p.zone_id for p in items}):
            zone_items = [p for p in items if p.zone_id == zone_id]
            for index, current in enumerate(zone_items):
                for other in zone_items[index + 1:]:
                    if _overlaps(current.start, current.end,
                                 other.start, other.end):
                        raise ScopeError(
                            f"区域 {zone_id} 存在重叠房位: "
                            f"{current.session_key} 与 {other.session_key}")

        digest = hash_object({
            "round_id": round_id,
            "stage_id": stage_id,
            "placements": items,
        })
        return cls(round_id, stage_id, items, observed_at, digest)

    def for_zone(self, zone_id: str) -> tuple[Placement, ...]:
        return tuple(p for p in self.placements if p.zone_id == zone_id)

    def zone_digest(self, zone_id: str) -> str:
        return hash_object(self.for_zone(zone_id))

    def zones(self) -> tuple[str, ...]:
        return tuple(sorted({p.zone_id for p in self.placements}))

    def session_zone(self, session_key: str) -> str | None:
        for placement in self.placements:
            if placement.session_key == session_key:
                return placement.zone_id
        return None


# ---------------------------------------------------------------------------
# 权限：按时刻判定，撤销只对未来生效；历史签发证据保留
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AuthorityGrant:
    grant_id: str
    principal_id: str
    role: Role
    zone_ids: tuple[str, ...]
    valid_from: datetime
    valid_until: datetime | None = None
    revoked_at: datetime | None = None
    reason: str = ""

    def active_at(self, at: datetime, zone_id: str | None = None,
                  role: Role | str | None = None) -> bool:
        wanted_role = Role(role) if isinstance(role, str) else role
        if wanted_role is not None and self.role != wanted_role:
            return False
        if zone_id is not None and zone_id not in self.zone_ids:
            return False
        if at < self.valid_from:
            return False
        if self.valid_until is not None and at > self.valid_until:
            return False
        if self.revoked_at is not None and at >= self.revoked_at:
            return False
        return True


@dataclass(frozen=True)
class AuthorityCheck:
    principal_id: str
    role: str
    zone_id: str
    checked_at: datetime
    grant_id: str
    grant_digest: str
    valid: bool = True


class AuthorityRegistry:
    """权限台账。撤销通过追加 ``revoked_at`` 生效，不删除历史授权事实。"""

    def __init__(self, grants: Iterable[AuthorityGrant] = ()) -> None:
        self.grants: list[AuthorityGrant] = list(grants)

    def add_grant(self, grant: AuthorityGrant) -> AuthorityGrant:
        self.grants.append(grant)
        return grant

    def revoke_grant(self, grant_id: str, at: datetime,
                     reason: str = "") -> None:
        for index, grant in enumerate(self.grants):
            if grant.grant_id == grant_id:
                self.grants[index] = replace(
                    grant, revoked_at=at,
                    reason="；".join(part for part in (grant.reason, reason)
                                    if part))
                return
        raise AuthorizationError(f"找不到授权 {grant_id}")

    def revoke_principal_role(self, principal_id: str, role: Role | str,
                              at: datetime, zone_id: str | None = None,
                              reason: str = "") -> list[str]:
        wanted_role = Role(role) if isinstance(role, str) else role
        revoked: list[str] = []
        for index, grant in enumerate(self.grants):
            if (grant.principal_id != principal_id
                    or grant.role != wanted_role
                    or grant.revoked_at is not None):
                continue
            if zone_id is not None and zone_id not in grant.zone_ids:
                continue
            self.grants[index] = replace(grant, revoked_at=at, reason=reason)
            revoked.append(grant.grant_id)
        if not revoked:
            raise AuthorizationError(
                f"{principal_id} 没有可撤销的 {wanted_role.value} 授权")
        return revoked

    def check(self, principal_id: str, role: Role | str, zone_id: str,
              at: datetime) -> AuthorityCheck:
        wanted_role = Role(role) if isinstance(role, str) else role
        matches = [grant for grant in self.grants
                   if grant.principal_id == principal_id
                   and grant.active_at(at, zone_id, wanted_role)]
        if not matches:
            raise AuthorizationError(
                f"{principal_id} 在 {at:%Y-%m-%d %H:%M} 对区域 {zone_id} "
                f"没有 {wanted_role.value} 权限")
        grant = max(matches, key=lambda item: item.valid_from)
        return AuthorityCheck(
            principal_id=principal_id, role=wanted_role.value,
            zone_id=zone_id, checked_at=at, grant_id=grant.grant_id,
            grant_digest=hash_object(grant))

    def authorized_zones(self, principal_id: str, role: Role | str,
                         at: datetime) -> tuple[str, ...]:
        wanted_role = Role(role) if isinstance(role, str) else role
        zones = {zone for grant in self.grants
                 if grant.principal_id == principal_id
                 and grant.active_at(at, role=wanted_role)
                 for zone in grant.zone_ids}
        return tuple(sorted(zones))


# ---------------------------------------------------------------------------
# 匿名复点材料：原始签到只留在台账对象内，公开结论只含聚合计数
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CheckInRecord:
    """模拟人员的不透明签到记录；不得进入外部核验清单。"""

    token: str
    zone_id: str
    stage_id: str
    checked_in_at: datetime
    status: str = "PRESENT"


@dataclass(frozen=True)
class RecountMaterial:
    material_id: str
    round_id: str
    stage_id: str
    zone_id: str
    placement_digest: str
    expected_count: int
    initial_count: int
    recount_count: int
    counted_count: int
    recounted_at: datetime
    collector_id: str
    ledger_hash: str
    records: tuple[CheckInRecord, ...] = ()
    reconciled: bool = False
    reconciliation_note: str = ""

    def verify_integrity(self) -> None:
        if not self.material_id:
            raise MaterialError("复点材料缺少 material_id")
        if self.ledger_hash != hash_object(self.records):
            raise MaterialError(f"复点材料 {self.material_id} 的签到台账哈希不符")
        accounted = sum(1 for record in self.records
                         if record.status in {"PRESENT", "LATE"})
        if accounted != self.counted_count or self.recount_count != self.counted_count:
            raise MaterialError(f"复点材料 {self.material_id} 计数与台账不一致")
        if not 0 <= self.counted_count <= self.expected_count:
            raise MaterialError(f"复点材料 {self.material_id} 计数越界")
        if self.initial_count != self.recount_count and not self.reconciled:
            raise MaterialError(
                f"初次点名 {self.initial_count} 与复点 {self.recount_count} "
                "不一致且没有已留痕的核对说明")
        if (self.initial_count != self.recount_count and self.reconciled
                and not self.reconciliation_note):
            raise MaterialError("差异已核对但缺少 reconciliation_note")


class RollCallLedger:
    """馆内匿名签到台账；可生成供审核的聚合复点材料。"""

    accounted_statuses = {"PRESENT", "LATE"}

    def __init__(self, round_id: str, stage_id: str, zone_id: str,
                 records: Iterable[CheckInRecord] = ()) -> None:
        self.round_id = round_id
        self.stage_id = stage_id
        self.zone_id = zone_id
        self.records = tuple(sorted(
            records, key=lambda record: (record.checked_in_at, record.token)))
        for record in self.records:
            if record.zone_id != zone_id or record.stage_id != stage_id:
                raise MaterialError("签到记录不属于该轮/阶段/区域")

    def ledger_hash(self) -> str:
        return hash_object(self.records)

    def accounted_count(self) -> int:
        return sum(1 for record in self.records
                   if record.status in self.accounted_statuses)

    def build_material(self, *, material_id: str, placement_digest: str,
                       expected_count: int, recounted_at: datetime,
                       collector_id: str,
                       initial_count: int | None = None,
                       reconciliation_note: str = "") -> RecountMaterial:
        counted = self.accounted_count()
        if expected_count < counted:
            raise MaterialError("应到人数小于实际签到人数，材料不能封账")
        initial = counted if initial_count is None else initial_count
        reconciled = initial == counted or bool(reconciliation_note)
        return RecountMaterial(
            material_id=material_id, round_id=self.round_id,
            stage_id=self.stage_id, zone_id=self.zone_id,
            placement_digest=placement_digest, expected_count=expected_count,
            initial_count=initial, recount_count=counted,
            counted_count=counted, recounted_at=recounted_at,
            collector_id=collector_id, ledger_hash=self.ledger_hash(),
            records=self.records, reconciled=reconciled,
            reconciliation_note=reconciliation_note)


# ---------------------------------------------------------------------------
# 版本化签署范围、证书、生命周期对象与公开视图
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SigningScope:
    scope_id: str
    round_id: str
    stage_id: str
    zone_id: str
    version: int
    placement_digest: str
    source_manifest_digest: str
    session_keys: tuple[str, ...]
    responsible_id: str
    created_at: datetime
    reason: str = ""
    scope_hash: str = ""


@dataclass
class ConclusionDraft:
    draft_id: str
    conclusion_id: str
    scope: SigningScope
    material: RecountMaterial
    prepared_by: str
    prepared_at: datetime


@dataclass(frozen=True)
class SigningCertificate:
    conclusion_id: str
    version: int
    round_id: str
    stage_id: str
    zone_id: str
    coverage_zone_ids: tuple[str, ...]
    session_keys: tuple[str, ...]
    scope_id: str
    scope_hash: str
    placement_digest: str
    material_id: str
    material_hash: str
    expected_count: int
    present_count: int
    missing_count: int
    signed_by: str
    signed_at: datetime
    authority_check: AuthorityCheck
    key_id: str = DEFAULT_KEY_ID
    seal_hash: str = ""
    signature: str = ""


@dataclass(frozen=True)
class PublicationReceipt:
    conclusion_id: str
    version: int
    certificate_hash: str
    publisher_id: str
    published_at: datetime
    authority_check: AuthorityCheck
    receipt_hash: str = ""
    signature: str = ""


@dataclass(frozen=True)
class Objection:
    objection_id: str
    conclusion_id: str
    version: int
    objector_id: str
    reason: str
    filed_at: datetime
    status: ObjectionStatus = ObjectionStatus.OPEN
    resolved_at: datetime | None = None
    resolution: str = ""


@dataclass(frozen=True)
class AuditEvent:
    event_id: str
    at: datetime
    action: str
    actor: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class ConclusionRecord:
    conclusion_id: str
    version: int
    certificate: SigningCertificate
    material: RecountMaterial
    status: ConclusionStatus
    publication: PublicationReceipt | None = None
    objection: Objection | None = None
    events: list[AuditEvent] = field(default_factory=list)


@dataclass(frozen=True)
class PublicCountView:
    conclusion_id: str
    version: int
    status: str
    round_id: str
    stage_id: str
    zone_id: str
    coverage_zones: tuple[str, ...]
    expected_count: int
    present_count: int
    missing_count: int
    material_id: str
    material_hash: str
    scope_id: str
    scope_hash: str
    placement_digest: str
    signed_by: str
    signed_at: datetime
    published_by: str | None
    published_at: datetime | None
    signature_valid: bool

    def to_dict(self) -> dict[str, Any]:
        return json.loads(canonical_json(self))


@dataclass(frozen=True)
class VerificationReceipt:
    conclusion_id: str
    version: int
    status: str
    round_id: str
    stage_id: str
    zone_id: str
    coverage_zones: tuple[str, ...]
    expected_count: int
    present_count: int
    missing_count: int
    seal_hash: str
    signature_valid: bool
    authority_valid_at_signing: bool
    publication_valid: bool
    placement_current: bool
    current_sealable: bool
    verified_at: datetime
    message: str

    def to_dict(self) -> dict[str, Any]:
        return json.loads(canonical_json(self))


@dataclass(frozen=True)
class CoverageItem:
    conclusion_id: str
    version: int
    zone_id: str
    certificate_hash: str
    scope_hash: str
    placement_digest: str
    expected_count: int
    present_count: int
    missing_count: int


@dataclass(frozen=True)
class CompatibilityReport:
    round_id: str
    stage_id: str
    ok: bool
    items: tuple[CoverageItem, ...]
    conflicts: tuple[str, ...]


@dataclass(frozen=True)
class FullCoverageDeclaration:
    declaration_id: str
    round_id: str
    stage_id: str
    zone_ids: tuple[str, ...]
    items: tuple[CoverageItem, ...]
    expected_total: int
    present_total: int
    missing_total: int
    reviewed_by: str
    reviewed_at: datetime
    key_id: str = DEFAULT_KEY_ID
    declaration_hash: str = ""
    signature: str = ""


# ---------------------------------------------------------------------------
# 唯一一次重新联系负责人的闸门
# ---------------------------------------------------------------------------


class RecontactGate:
    """晚到换房消息的联系次数闸门：每条消息最多重新联系一次负责人。"""

    def __init__(self) -> None:
        self.attempts: dict[str, int] = {}
        self.contacts: list[tuple[str, datetime, Any]] = []

    def request_once(self, message_id: str, at: datetime,
                    contact: Callable[[], Any]) -> Any:
        if self.attempts.get(message_id, 0) >= 1:
            raise RecontactLimitError(
                f"换房消息 {message_id} 已经重新联系过负责人，不能再次联系")
        self.attempts[message_id] = 1
        result = contact()
        self.contacts.append((message_id, at, result))
        return result


# ---------------------------------------------------------------------------
# 独立审核/封账服务
# ---------------------------------------------------------------------------


class SealService:
    """生成范围、签发/发布结论、处理异议与撤销，并提供核验材料。"""

    def __init__(self, authorities: AuthorityRegistry | None = None,
                 signing_key: bytes | str = DEFAULT_SIGNING_KEY,
                 key_id: str = DEFAULT_KEY_ID) -> None:
        self.authorities = authorities or AuthorityRegistry()
        self.key = signing_key.encode("utf-8") if isinstance(signing_key, str) \
            else bytes(signing_key)
        self.key_id = key_id
        self.scopes: dict[str, SigningScope] = {}
        self.drafts: dict[str, ConclusionDraft] = {}
        self.conclusions: dict[str, list[ConclusionRecord]] = {}
        self.manifests: dict[tuple[str, str], PlacementManifest] = {}
        self.declarations: dict[str, FullCoverageDeclaration] = {}
        self.events: list[AuditEvent] = []
        self._seq = 0
        self._event_seq = 0

    # -- 基础辅助 ----------------------------------------------------------
    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:04d}"

    def _event(self, at: datetime, action: str, actor: str,
               **detail: Any) -> AuditEvent:
        self._event_seq += 1
        event = AuditEvent(f"EVT-{self._event_seq:05d}", at, action,
                           actor, detail)
        self.events.append(event)
        return event

    def _sign(self, message: str) -> str:
        return hmac_sign(self.key, message)

    @staticmethod
    def _excluding_hash_fields(obj: Any, excluded: set[str]) -> dict[str, Any]:
        return {item.name: getattr(obj, item.name)
                for item in fields(obj) if item.name not in excluded}

    def _certificate_hash(self, certificate: SigningCertificate) -> str:
        return hash_object(self._excluding_hash_fields(
            certificate, {"seal_hash", "signature"}))

    def _receipt_hash(self, receipt: PublicationReceipt) -> str:
        return hash_object(self._excluding_hash_fields(
            receipt, {"receipt_hash", "signature"}))

    def _declaration_hash(self, declaration: FullCoverageDeclaration) -> str:
        return hash_object(self._excluding_hash_fields(
            declaration, {"declaration_hash", "signature"}))

    def verify_certificate(self, certificate: SigningCertificate) -> bool:
        try:
            if not hmac.compare_digest(
                    self._certificate_hash(certificate),
                    certificate.seal_hash):
                return False
            return hmac.compare_digest(
                self._sign(certificate.seal_hash), certificate.signature)
        except (TypeError, ValueError):
            return False

    def verify_publication(self, receipt: PublicationReceipt) -> bool:
        try:
            if not hmac.compare_digest(self._receipt_hash(receipt),
                                       receipt.receipt_hash):
                return False
            return hmac.compare_digest(
                self._sign(receipt.receipt_hash), receipt.signature)
        except (TypeError, ValueError):
            return False

    def verify_declaration(self, declaration: FullCoverageDeclaration) -> bool:
        try:
            if not hmac.compare_digest(self._declaration_hash(declaration),
                                       declaration.declaration_hash):
                return False
            return hmac.compare_digest(
                self._sign(declaration.declaration_hash),
                declaration.signature)
        except (TypeError, ValueError):
            return False

    def get_record(self, conclusion_id: str,
                   version: int | None = None) -> ConclusionRecord:
        versions = self.conclusions.get(conclusion_id)
        if not versions:
            raise RollcallError(f"找不到清点结论 {conclusion_id}")
        if version is None:
            return versions[-1]
        for record in versions:
            if record.version == version:
                return record
        raise RollcallError(f"结论 {conclusion_id} 没有版本 v{version}")

    def history(self, conclusion_id: str) -> tuple[ConclusionRecord, ...]:
        return tuple(self.conclusions.get(conclusion_id, ()))

    # -- 房位版本与签署范围 ------------------------------------------------
    def register_manifest(self, manifest: PlacementManifest) -> PlacementManifest:
        self.manifests[(manifest.round_id, manifest.stage_id)] = manifest
        return manifest

    def synchronize_placements(self, manifest: PlacementManifest,
                               at: datetime,
                               actor: str = "placement-sync") -> list[ConclusionRecord]:
        """载入最新已确认房位，并把受影响的现行结论标记为须复点/替代。"""
        self.register_manifest(manifest)
        stale: list[ConclusionRecord] = []
        for records in self.conclusions.values():
            for record in records:
                if record.status != ConclusionStatus.PUBLISHED:
                    continue
                cert = record.certificate
                current_digest = manifest.zone_digest(cert.zone_id)
                session_moved = any(
                    manifest.session_zone(key) != cert.zone_id
                    for key in cert.session_keys)
                if cert.placement_digest != current_digest or session_moved:
                    record.status = ConclusionStatus.SUPERSEDED
                    event = self._event(
                        at, "PLACEMENT_CHANGED_RECOUNT_REQUIRED", actor,
                        conclusion_id=cert.conclusion_id,
                        version=cert.version, zone_id=cert.zone_id,
                        old_placement_digest=cert.placement_digest,
                        current_placement_digest=current_digest,
                        session_moved=session_moved)
                    record.events.append(event)
                    stale.append(record)
        self._event(at, "PLACEMENT_EPOCH_SYNCHRONIZED", actor,
                    round_id=manifest.round_id, stage_id=manifest.stage_id,
                    zones=list(manifest.zones()),
                    stale_conclusions=[r.certificate.conclusion_id for r in stale])
        return stale

    def create_scope(self, *, round_id: str, stage_id: str, zone_id: str,
                     responsible_id: str, created_at: datetime,
                     manifest: PlacementManifest | None = None,
                     scope_id: str | None = None, reason: str = "") -> SigningScope:
        manifest = manifest or self.manifests.get((round_id, stage_id))
        if manifest is None:
            raise ScopeError(
                f"缺少 {round_id}/{stage_id} 的已确认房位清单，不能生成范围")
        if manifest.round_id != round_id or manifest.stage_id != stage_id:
            raise ScopeError("房位清单与演练轮次/阶段不一致")
        self.authorities.check(responsible_id, Role.LEAD, zone_id, created_at)

        zone_placements = manifest.for_zone(zone_id)
        if not zone_placements:
            raise ScopeError(f"区域 {zone_id} 没有确已迁入的房位")

        lineage = [scope for scope in self.scopes.values()
                   if (scope.round_id, scope.stage_id, scope.zone_id)
                   == (round_id, stage_id, zone_id)]
        version = len(lineage) + 1
        sid = scope_id or f"SCOPE-{round_id}-{zone_id}-v{version}"
        if sid in self.scopes:
            raise ScopeError(f"签署范围 ID 已存在: {sid}")

        scope = SigningScope(
            scope_id=sid, round_id=round_id, stage_id=stage_id,
            zone_id=zone_id, version=version,
            placement_digest=hash_object(zone_placements),
            source_manifest_digest=manifest.digest,
            session_keys=tuple(p.session_key for p in zone_placements),
            responsible_id=responsible_id, created_at=created_at,
            reason=reason)
        scope = replace(scope, scope_hash=hash_object(
            self._excluding_hash_fields(scope, {"scope_hash"})))
        self.scopes[sid] = scope
        event = self._event(
            created_at, "SCOPE_CREATED", responsible_id, scope_id=sid,
            version=version, zone_id=zone_id,
            placement_digest=scope.placement_digest,
            session_keys=list(scope.session_keys))
        # 范围本身不持有 events；服务事件流已记录。
        return scope

    # -- 草稿、签发、发布 --------------------------------------------------
    def _validate_material(self, scope: SigningScope,
                           material: RecountMaterial) -> None:
        material.verify_integrity()
        if material.round_id != scope.round_id:
            raise MaterialError("复点材料的轮次与签署范围不一致")
        if material.stage_id != scope.stage_id:
            raise MaterialError("复点材料的演练阶段与签署范围不一致")
        if material.zone_id != scope.zone_id:
            raise MaterialError("复点材料的区域与签署范围不一致")
        if material.placement_digest != scope.placement_digest:
            raise MaterialError(
                "复点材料基于旧房位版本；房位已变更，必须在新区域重新复点")

    def prepare_draft(self, *, conclusion_id: str, scope: SigningScope,
                      material: RecountMaterial, prepared_by: str,
                      prepared_at: datetime,
                      draft_id: str | None = None) -> ConclusionDraft:
        if scope.scope_id not in self.scopes:
            raise ScopeError("签署范围未在审核服务登记")
        self._validate_material(scope, material)
        did = draft_id or self._next_id("DRAFT")
        if did in self.drafts:
            raise SealStateError(f"清点草稿 ID 已存在: {did}")
        draft = ConclusionDraft(did, conclusion_id, scope, material,
                                prepared_by, prepared_at)
        self.drafts[did] = draft
        self._event(prepared_at, "DRAFT_PREPARED", prepared_by,
                    draft_id=did, conclusion_id=conclusion_id,
                    scope_id=scope.scope_id, zone_id=scope.zone_id)
        return draft

    def sign_draft(self, draft_id: str, signer_id: str,
                   signed_at: datetime) -> ConclusionRecord:
        draft = self.drafts.get(draft_id)
        if draft is None:
            raise SealStateError(f"草稿 {draft_id} 不存在或已签发")
        scope = draft.scope
        material = draft.material

        # 关键不变量：即使草稿早已准备，签署瞬间仍按当前权限台账核验。
        authority = self.authorities.check(
            signer_id, Role.LEAD, scope.zone_id, signed_at)
        self._validate_material(scope, material)

        versions = self.conclusions.setdefault(draft.conclusion_id, [])
        version = len(versions) + 1
        certificate = SigningCertificate(
            conclusion_id=draft.conclusion_id, version=version,
            round_id=scope.round_id, stage_id=scope.stage_id,
            zone_id=scope.zone_id, coverage_zone_ids=(scope.zone_id,),
            session_keys=scope.session_keys, scope_id=scope.scope_id,
            scope_hash=scope.scope_hash,
            placement_digest=scope.placement_digest,
            material_id=material.material_id,
            material_hash=hash_object(material),
            expected_count=material.expected_count,
            present_count=material.counted_count,
            missing_count=material.expected_count - material.counted_count,
            signed_by=signer_id, signed_at=signed_at,
            authority_check=authority, key_id=self.key_id)
        seal_hash = self._certificate_hash(certificate)
        certificate = replace(certificate, seal_hash=seal_hash,
                              signature=self._sign(seal_hash))

        record = ConclusionRecord(
            conclusion_id=draft.conclusion_id, version=version,
            certificate=certificate, material=material,
            status=ConclusionStatus.SIGNED)
        versions.append(record)
        self.drafts.pop(draft_id)
        event = self._event(
            signed_at, "CONCLUSION_SIGNED", signer_id,
            conclusion_id=draft.conclusion_id, version=version,
            scope_id=scope.scope_id, zone_id=scope.zone_id,
            authority_grant_id=authority.grant_id,
            seal_hash=seal_hash)
        record.events.append(event)
        return record

    def publish(self, conclusion_id: str, *, publisher_id: str,
                published_at: datetime,
                version: int | None = None) -> ConclusionRecord:
        record = self.get_record(conclusion_id, version)
        if record.status != ConclusionStatus.SIGNED:
            raise SealStateError(
                f"结论 {conclusion_id} v{record.version} 当前状态 "
                f"{record.status.value}，不能发布")
        cert = record.certificate

        # 发布岗权限按发布时刻核验；负责人权限按签署时刻做历史核验。
        publisher_auth = self.authorities.check(
            publisher_id, Role.PUBLISHER, cert.zone_id, published_at)
        self.authorities.check(cert.signed_by, Role.LEAD, cert.zone_id,
                               cert.signed_at)

        receipt = PublicationReceipt(
            conclusion_id=conclusion_id, version=cert.version,
            certificate_hash=cert.seal_hash, publisher_id=publisher_id,
            published_at=published_at, authority_check=publisher_auth)
        receipt_hash = self._receipt_hash(receipt)
        receipt = replace(receipt, receipt_hash=receipt_hash,
                          signature=self._sign(receipt_hash))
        record.publication = receipt
        record.status = ConclusionStatus.PUBLISHED

        for old in self.conclusions[conclusion_id][:-1]:
            if old.status in (ConclusionStatus.PUBLISHED,
                              ConclusionStatus.SUSPENDED):
                old.status = ConclusionStatus.SUPERSEDED
                event = self._event(
                    published_at, "OLD_VERSION_SUPERSEDED", publisher_id,
                    conclusion_id=conclusion_id, old_version=old.version,
                    new_version=cert.version)
                old.events.append(event)

        event = self._event(
            published_at, "CONCLUSION_PUBLISHED", publisher_id,
            conclusion_id=conclusion_id, version=cert.version,
            zone_id=cert.zone_id, receipt_hash=receipt_hash,
            publisher_grant_id=publisher_auth.grant_id)
        record.events.append(event)
        return record

    def seal_stage_conclusion(self, *, conclusion_id: str,
                              scope: SigningScope,
                              material: RecountMaterial,
                              prepared_by: str, prepared_at: datetime,
                              signer_id: str, signed_at: datetime,
                              publisher_id: str, published_at: datetime,
                              draft_id: str | None = None) -> ConclusionRecord:
        """一步完成“准备草稿 → 负责人签发 → 发布岗外发”。"""
        draft = self.prepare_draft(
            conclusion_id=conclusion_id, scope=scope, material=material,
            prepared_by=prepared_by, prepared_at=prepared_at,
            draft_id=draft_id)
        record = self.sign_draft(draft.draft_id, signer_id, signed_at)
        return self.publish(conclusion_id, publisher_id=publisher_id,
                           published_at=published_at, version=record.version)

    # -- 异议、挂起、撤销 --------------------------------------------------
    def suspend_for_objection(self, conclusion_id: str, *, auditor_id: str,
                             at: datetime, reason: str,
                             objector_id: str = "observer",
                             version: int | None = None,
                             objection_id: str | None = None) -> ConclusionRecord:
        record = self.get_record(conclusion_id, version)
        self.authorities.check(auditor_id, Role.AUDITOR,
                               record.certificate.zone_id, at)
        if record.status not in (ConclusionStatus.SIGNED,
                                 ConclusionStatus.PUBLISHED):
            raise SealStateError(
                f"状态 {record.status.value} 的结论不能异议挂起")
        objection = Objection(
            objection_id=objection_id or self._next_id("OBJ"),
            conclusion_id=conclusion_id, version=record.version,
            objector_id=objector_id, reason=reason, filed_at=at)
        record.objection = objection
        record.status = ConclusionStatus.SUSPENDED
        event = self._event(at, "OBJECTION_SUSPENDED", auditor_id,
                            conclusion_id=conclusion_id,
                            version=record.version,
                            objection_id=objection.objection_id,
                            reason=reason)
        record.events.append(event)
        return record

    def resolve_objection(self, conclusion_id: str, *, auditor_id: str,
                         at: datetime, uphold: bool, resolution: str = "",
                         version: int | None = None) -> ConclusionRecord:
        record = self.get_record(conclusion_id, version)
        self.authorities.check(auditor_id, Role.AUDITOR,
                               record.certificate.zone_id, at)
        objection = record.objection
        if objection is None or objection.status != ObjectionStatus.OPEN:
            raise SealStateError("该结论没有待处理的开放异议")
        if uphold:
            record.status = ConclusionStatus.REVOKED
            record.objection = replace(
                objection, status=ObjectionStatus.UPHELD, resolved_at=at,
                resolution=resolution or "异议成立，撤销该版本")
            action = "OBJECTION_UPHELD_REVOKED"
        else:
            record.status = (ConclusionStatus.PUBLISHED
                             if record.publication is not None
                             else ConclusionStatus.SIGNED)
            record.objection = replace(
                objection, status=ObjectionStatus.REJECTED, resolved_at=at,
                resolution=resolution or "异议不成立，恢复原状态")
            action = "OBJECTION_REJECTED_REINSTATED"
        event = self._event(at, action, auditor_id,
                            conclusion_id=conclusion_id,
                            version=record.version,
                            objection_id=objection.objection_id)
        record.events.append(event)
        return record

    def revoke(self, conclusion_id: str, *, auditor_id: str, at: datetime,
               reason: str, version: int | None = None) -> ConclusionRecord:
        record = self.get_record(conclusion_id, version)
        self.authorities.check(auditor_id, Role.AUDITOR,
                               record.certificate.zone_id, at)
        if record.status in (ConclusionStatus.REVOKED,
                             ConclusionStatus.SUPERSEDED):
            raise SealStateError(
                f"结论已处于 {record.status.value}，不能重复撤销")
        record.status = ConclusionStatus.REVOKED
        event = self._event(at, "CONCLUSION_REVOKED", auditor_id,
                            conclusion_id=conclusion_id,
                            version=record.version, reason=reason)
        record.events.append(event)
        return record

    def revoke_pending(self, conclusion_id: str, *, auditor_id: str,
                       at: datetime, reason: str,
                       version: int | None = None) -> ConclusionRecord:
        """撤销“已签发但尚未外发”的待外发版本。"""
        record = self.get_record(conclusion_id, version)
        if record.status != ConclusionStatus.SIGNED or \
                record.publication is not None:
            raise SealStateError(
                "只有 SIGNED 且没有发布回执的待外发版本可以按此流程撤销")
        return self.revoke(conclusion_id, auditor_id=auditor_id, at=at,
                           reason=reason, version=version)

    # -- 多区相容性与受保护的全集声明 -------------------------------------
    def compatibility_report(self, round_id: str, stage_id: str,
                             required_zones: Iterable[str] | None = None
                             ) -> CompatibilityReport:
        records = [record for versions in self.conclusions.values()
                   for record in versions
                   if record.certificate.round_id == round_id
                   and record.certificate.stage_id == stage_id
                   and record.status == ConclusionStatus.PUBLISHED]

        conflicts: list[str] = []
        items: list[CoverageItem] = []
        zone_by_record: dict[str, ConclusionRecord] = {}
        seen_session_keys: dict[str, str] = {}
        manifest = self.manifests.get((round_id, stage_id))
        wanted_zones = tuple(sorted(required_zones)) if required_zones is not None \
            else (manifest.zones() if manifest is not None else ())

        for record in sorted(records, key=lambda r: r.certificate.zone_id):
            cert = record.certificate
            if not self.verify_certificate(cert):
                conflicts.append(
                    f"{cert.conclusion_id} v{cert.version} 签名/哈希失效")
            try:
                record.material.verify_integrity()
            except MaterialError as exc:
                conflicts.append(str(exc))
            if record.objection is not None and \
                    record.objection.status == ObjectionStatus.OPEN:
                conflicts.append(
                    f"{cert.conclusion_id} v{cert.version} 仍有开放异议")
            if cert.zone_id in zone_by_record:
                conflicts.append(f"区域 {cert.zone_id} 存在多张现行结论")
            zone_by_record[cert.zone_id] = record

            for session_key in cert.session_keys:
                owner = seen_session_keys.get(session_key)
                if owner is not None and owner != cert.zone_id:
                    conflicts.append(
                        f"场次 {session_key} 同时被区域 {owner} 与 "
                        f"{cert.zone_id} 的结论覆盖")
                seen_session_keys[session_key] = cert.zone_id

            if manifest is not None and cert.placement_digest != \
                    manifest.zone_digest(cert.zone_id):
                conflicts.append(
                    f"区域 {cert.zone_id} 的结论基于旧房位版本，须复点")

            items.append(CoverageItem(
                conclusion_id=cert.conclusion_id, version=cert.version,
                zone_id=cert.zone_id, certificate_hash=cert.seal_hash,
                scope_hash=cert.scope_hash,
                placement_digest=cert.placement_digest,
                expected_count=cert.expected_count,
                present_count=cert.present_count,
                missing_count=cert.missing_count))

        if wanted_zones:
            covered = set(zone_by_record)
            missing = sorted(set(wanted_zones) - covered)
            extra = sorted(covered - set(wanted_zones))
            if missing:
                conflicts.append(f"全集缺少合规区域结论: {', '.join(missing)}")
            if extra:
                conflicts.append(f"存在未纳入全集范围的区域结论: {', '.join(extra)}")

        return CompatibilityReport(
            round_id=round_id, stage_id=stage_id,
            ok=not conflicts, items=tuple(items),
            conflicts=tuple(conflicts))

    def issue_full_coverage(self, *, declaration_id: str | None,
                            round_id: str, stage_id: str,
                            reviewer_id: str, reviewed_at: datetime,
                            required_zones: Iterable[str] | None = None
                            ) -> FullCoverageDeclaration:
        # 全集复核不使用单区 LEAD/PUBLISHER 权限；审核者必须对报告覆盖的
        # 每个区域持有 AUDITOR 授权（显式列区或 "*" 通配）。
        report = self.compatibility_report(round_id, stage_id, required_zones)
        if not report.ok:
            raise CompatibilityError("；".join(report.conflicts))
        if not report.items:
            raise CompatibilityError("没有任何已发布区域结论，不能签署全集声明")

        zones = tuple(sorted({item.zone_id for item in report.items}))
        # 至少核验审核者对每个覆盖区都有审核权（支持 "*" 通配授权）。
        for zone in zones:
            grants = [g for g in self.authorities.grants
                      if g.principal_id == reviewer_id
                      and g.role == Role.AUDITOR
                      and g.active_at(reviewed_at)]
            if not any(zone in g.zone_ids or "*" in g.zone_ids for g in grants):
                raise AuthorizationError(
                    f"集中复核人 {reviewer_id} 对区域 {zone} 没有审核权限")

        did = declaration_id or self._next_id("FULL")
        declaration = FullCoverageDeclaration(
            declaration_id=did, round_id=round_id, stage_id=stage_id,
            zone_ids=zones, items=report.items,
            expected_total=sum(i.expected_count for i in report.items),
            present_total=sum(i.present_count for i in report.items),
            missing_total=sum(i.missing_count for i in report.items),
            reviewed_by=reviewer_id, reviewed_at=reviewed_at,
            key_id=self.key_id)
        declaration = replace(
            declaration,
            declaration_hash=self._declaration_hash(declaration))
        declaration = replace(
            declaration,
            signature=self._sign(declaration.declaration_hash))
        self.declarations[did] = declaration
        self._event(reviewed_at, "FULL_COVERAGE_DECLARED", reviewer_id,
                    declaration_id=did, zones=list(zones),
                    expected_total=declaration.expected_total)
        return declaration


# ---------------------------------------------------------------------------
# 外部联络席：只看授权区域的聚合结论
# ---------------------------------------------------------------------------


class ExternalCountPortal:
    def __init__(self, service: SealService) -> None:
        self.service = service

    def authorized_zones(self, liaison_id: str,
                          at: datetime | None = None) -> tuple[str, ...]:
        zones = self.service.authorities.authorized_zones(
            liaison_id, Role.LIAISON, at or now_utc())
        if not zones:
            raise AuthorizationError(
                f"外部联络席 {liaison_id} 在该时刻没有任何授权区域")
        return zones

    @staticmethod
    def public_view(record: ConclusionRecord,
                    signature_valid: bool = True) -> PublicCountView:
        cert = record.certificate
        return PublicCountView(
            conclusion_id=cert.conclusion_id, version=cert.version,
            status=record.status.value, round_id=cert.round_id,
            stage_id=cert.stage_id, zone_id=cert.zone_id,
            coverage_zones=cert.coverage_zone_ids,
            expected_count=cert.expected_count,
            present_count=cert.present_count,
            missing_count=cert.missing_count,
            material_id=cert.material_id, material_hash=cert.material_hash,
            scope_id=cert.scope_id, scope_hash=cert.scope_hash,
            placement_digest=cert.placement_digest,
            signed_by=cert.signed_by, signed_at=cert.signed_at,
            published_by=record.publication.publisher_id
            if record.publication else None,
            published_at=record.publication.published_at
            if record.publication else None,
            signature_valid=signature_valid)

    def list_conclusions(self, liaison_id: str,
                         at: datetime | None = None
                         ) -> list[PublicCountView]:
        moment = at or now_utc()
        zones = set(self.authorized_zones(liaison_id, moment))
        views: list[PublicCountView] = []
        for records in self.service.conclusions.values():
            for record in records:
                if record.status == ConclusionStatus.PUBLISHED \
                        and record.certificate.zone_id in zones:
                    views.append(self.public_view(
                        record, self.service.verify_certificate(
                            record.certificate)))
        return sorted(views, key=lambda view: (
            view.round_id, view.stage_id, view.zone_id, view.version))

    def get_conclusion(self, liaison_id: str, conclusion_id: str,
                       at: datetime | None = None) -> PublicCountView:
        moment = at or now_utc()
        zones = set(self.authorized_zones(liaison_id, moment))
        record = self.service.get_record(conclusion_id)
        if record.certificate.zone_id not in zones:
            raise AuthorizationError(
                f"联络席 {liaison_id} 无权读取区域 {record.certificate.zone_id}")
        if record.status != ConclusionStatus.PUBLISHED:
            raise RollcallError(
                f"结论 {conclusion_id} 当前为 {record.status.value}，"
                "不是可对外取得的现行封账")
        return self.public_view(record,
                                self.service.verify_certificate(
                                    record.certificate))

    def get_history_version(self, liaison_id: str, conclusion_id: str,
                            version: int, at: datetime | None = None
                            ) -> PublicCountView:
        """授权回查已如实发出的旧版；仍只返回聚合公开字段。"""
        moment = at or now_utc()
        zones = set(self.authorized_zones(liaison_id, moment))
        record = self.service.get_record(conclusion_id, version)
        if record.certificate.zone_id not in zones:
            raise AuthorizationError(
                f"联络席 {liaison_id} 无权回查区域 {record.certificate.zone_id}")
        return self.public_view(record,
                                self.service.verify_certificate(
                                    record.certificate))


# ---------------------------------------------------------------------------
# 不含个人字段的第三方核验入口
# ---------------------------------------------------------------------------


class PublicVerificationEntry:
    def __init__(self, service: SealService) -> None:
        self.service = service

    def verify(self, conclusion_id: str, version: int | None = None,
               at: datetime | None = None) -> VerificationReceipt:
        record = self.service.get_record(conclusion_id, version)
        cert = record.certificate
        moment = at or now_utc()
        signature_valid = self.service.verify_certificate(cert)

        try:
            self.service.authorities.check(
                cert.signed_by, Role.LEAD, cert.zone_id, cert.signed_at)
            authority_valid = True
        except AuthorizationError:
            authority_valid = False

        publication_valid = True
        if record.publication is not None:
            publication_valid = self.service.verify_publication(
                record.publication)
            try:
                self.service.authorities.check(
                    record.publication.publisher_id, Role.PUBLISHER,
                    cert.zone_id, record.publication.published_at)
            except AuthorizationError:
                publication_valid = False

        placement_current = True
        manifest = self.service.manifests.get((cert.round_id, cert.stage_id))
        if manifest is not None:
            placement_current = (
                cert.placement_digest
                == manifest.zone_digest(cert.zone_id)
                and all(manifest.session_zone(key) == cert.zone_id
                        for key in cert.session_keys))

        current_sealable = (
            record.status == ConclusionStatus.PUBLISHED
            and signature_valid and authority_valid
            and publication_valid and placement_current)
        if record.status == ConclusionStatus.PUBLISHED and placement_current:
            message = "结论完整且覆盖区域与当前已确认房位一致，可作为本轮封账核验"
        elif record.status == ConclusionStatus.SUPERSEDED:
            message = "旧版签名真实，但房位/范围已变更；只能授权回查，不能替代本轮复点结论"
        elif record.status == ConclusionStatus.SUSPENDED:
            message = "结论因异议挂起，暂不能作为有效封账"
        elif record.status == ConclusionStatus.REVOKED:
            message = "结论已撤销，不能作为封账"
        elif record.status == ConclusionStatus.SIGNED:
            message = "结论已签发但尚未完成发布"
        else:
            message = "结论状态不满足现行封账条件"

        return VerificationReceipt(
            conclusion_id=conclusion_id, version=cert.version,
            status=record.status.value, round_id=cert.round_id,
            stage_id=cert.stage_id, zone_id=cert.zone_id,
            coverage_zones=cert.coverage_zone_ids,
            expected_count=cert.expected_count,
            present_count=cert.present_count,
            missing_count=cert.missing_count, seal_hash=cert.seal_hash,
            signature_valid=signature_valid,
            authority_valid_at_signing=authority_valid,
            publication_valid=publication_valid,
            placement_current=placement_current,
            current_sealable=current_sealable, verified_at=moment,
            message=message)

    def export_manifest(self, conclusion_id: str,
                        version: int | None = None) -> dict[str, Any]:
        receipt = self.verify(conclusion_id, version)
        record = self.service.get_record(conclusion_id, version)
        return {
            "verification": receipt.to_dict(),
            "conclusion": ExternalCountPortal.public_view(
                record, self.service.verify_certificate(
                    record.certificate)).to_dict(),
        }
