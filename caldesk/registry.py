"""收件方本地登记：主管批准范围、隔离配置存储与审计轨迹。

导入器只相信 *本馆登记* 的事实，不接受公报自我扩权：

* :class:`ServiceRegistry` —— 主管批准的发件服务名单、验签密钥与栏目范围；
* :class:`QuarantineStore` —— 获准数据写入隔离的受托配置，与运行引擎分开；
  未获准的栏目/条目进待审批区，绝不进生产配置；
* :class:`AuditTrail` —— 每次导入的可核解释：来源、版本、摘要、决定、理由。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

# 受托配置允许的全部栏目。自由文字类（notes）按普通数据读写，
# 永远不参与策略判断；只有房位/时段能驱动运行配置。
ROOM_COLUMN = "room"
START_COLUMN = "start"
END_COLUMN = "end"
NOTES_COLUMN = "notes"
CONTROL_COLUMNS = frozenset((ROOM_COLUMN, START_COLUMN, END_COLUMN))
DATA_COLUMNS = frozenset((NOTES_COLUMN,))
APPROVABLE_COLUMNS = CONTROL_COLUMNS | DATA_COLUMNS


class RegistryError(Exception):
    """登记/批准范围不满足。"""


@dataclass(frozen=True)
class ServiceRegistration:
    service_id: str
    hmac_key: bytes
    approved_columns: frozenset[str]
    approved_rooms: frozenset[str]
    description: str = ""

    def column_in_scope(self, column: str) -> bool:
        return column in self.approved_columns

    def room_in_scope(self, room: str) -> bool:
        return room in self.approved_rooms


class ServiceRegistry:
    """主管批准的服务名单。未登记服务一律不验、不收。"""

    def __init__(self) -> None:
        self._services: dict[str, ServiceRegistration] = {}

    def register(self, registration: ServiceRegistration) -> None:
        if not registration.approved_columns <= APPROVABLE_COLUMNS:
            raise RegistryError(
                f"不能批准未知栏目: "
                f"{sorted(registration.approved_columns - APPROVABLE_COLUMNS)}")
        if not CONTROL_COLUMNS <= registration.approved_columns:
            raise RegistryError("房位与时段三个控制栏目必须同时批准")
        self._services[registration.service_id] = registration

    def get(self, service_id: str) -> ServiceRegistration:
        if service_id not in self._services:
            raise RegistryError(f"服务 {service_id} 不在主管批准名单内")
        return self._services[service_id]

    def is_registered(self, service_id: str) -> bool:
        return service_id in self._services

    def public_roster(self) -> list[dict]:
        """现行公开服务名单：只暴露可公开的批准事实，不含密钥。"""
        return [
            {"service_id": r.service_id,
             "approved_columns": sorted(r.approved_columns),
             "approved_rooms": sorted(r.approved_rooms),
             "description": r.description}
            for r in sorted(self._services.values(),
                            key=lambda r: r.service_id)
        ]


@dataclass(frozen=True)
class StoredSlot:
    room: str
    start: str          # RFC3339 UTC
    end: str


@dataclass(frozen=True)
class StoredEntry:
    entry_id: str
    slot: StoredSlot
    notes: str = ""


@dataclass(frozen=True)
class PendingItem:
    """等待独立审批的栏目/条目：留在隔离区，不进生产配置。"""

    service_id: str
    bulletin_id: str
    version: int
    entry_id: str
    column: str
    value: object
    reason: str


@dataclass
class ConfigVersion:
    """一次导入落地为一个事务版本（整份成功才写）。"""

    transaction_id: str
    service_id: str
    bulletin_id: str
    version: int
    digest: str
    committed_at: datetime
    entries: list[StoredEntry]


class QuarantineStore:
    """隔离的受托配置：获准条目与待审批栏目分区存放。"""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], StoredEntry] = {}
        self._versions: list[ConfigVersion] = []
        self._pending: list[PendingItem] = []
        self._tx_seq = 0

    # -- 生产配置（仅获准数据）------------------------------------------
    def commit(self, service_id: str, bulletin_id: str, version: int,
               digest: str, entries: list[StoredEntry],
               committed_at: datetime) -> ConfigVersion:
        """整份事务落地：同一公报版本只提交一次，重放不重复生效。"""
        if any(v.bulletin_id == bulletin_id and v.version >= version
               for v in self._versions):
            raise RegistryError(
                f"公报 {bulletin_id} 版本 {version} 已落地，拒绝重复事务")
        self._tx_seq += 1
        tx = ConfigVersion(
            transaction_id=f"TX-{self._tx_seq:04d}",
            service_id=service_id, bulletin_id=bulletin_id,
            version=version, digest=digest,
            committed_at=committed_at, entries=list(entries))
        for e in entries:
            self._entries[(service_id, e.entry_id)] = e
        self._versions.append(tx)
        return tx

    def active_entries(self, service_id: str | None = None
                       ) -> list[StoredEntry]:
        out = [e for (sid, _id), e in sorted(self._entries.items())
               if service_id is None or sid == service_id]
        return out

    def active_versions(self) -> list[ConfigVersion]:
        return list(self._versions)

    # -- 待审批区 -------------------------------------------------------
    def hold_pending(self, item: PendingItem) -> None:
        self._pending.append(item)

    def pending_items(self) -> list[PendingItem]:
        return list(self._pending)

    def pending_columns(self) -> dict[str, set[str]]:
        """还在等审批的栏目：service_id -> 栏目集合。"""
        out: dict[str, set[str]] = {}
        for item in self._pending:
            out.setdefault(item.service_id, set()).add(item.column)
        return {sid: set(cols) for sid, cols in out.items()}


@dataclass(frozen=True)
class AuditRecord:
    transaction_id: str | None
    service_id: str
    bulletin_id: str
    version: int
    digest: str
    decision: str          # ACCEPTED | PARTIAL | QUARANTINED | REJECTED
    reason: str
    detail: dict = field(default_factory=dict)
    recorded_at: datetime | None = None


class AuditTrail:
    """只追加的审计轨迹，给每次导入留下可核解释。"""

    def __init__(self) -> None:
        self._records: list[AuditRecord] = []

    def record(self, record: AuditRecord) -> AuditRecord:
        self._records.append(record)
        return record

    def all(self) -> list[AuditRecord]:
        return list(self._records)

    def for_bulletin(self, bulletin_id: str) -> list[AuditRecord]:
        return [r for r in self._records if r.bulletin_id == bulletin_id]
