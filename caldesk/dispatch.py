"""预约发件服务：基于确已签发的公报（bulletin）生成可验导入说明。

信任边界
========

受托配置 *只允许* 房位与时段类控制字段：

================== ==================================================
层级               字段
================== ==================================================
控制字段（可入配置） ``slot.room``、``slot.start``、``slot.end``
普通数据（按数据读写） ``notes`` 等自由文字，只存数据、永不解释为指令
禁止成分            结构中出现未登记的额外栏目即拒，不允许边收边扩权
================== ==================================================

可验来源 / 版本 / 栏目资质
==========================

每份公报都带：

* ``service_id`` —— 来源服务标识，收件方凭本地登记的密钥验源；
* ``bulletin_id`` / ``version`` —— 版本身份，允许同一公报后续更正
  （version 单调递增），旧版本由收件方去重；
* ``columns`` —— 本公报实际使用的栏目名单（栏目资质随公报声明）；
* ``digest`` —— 对 *规范化后的载荷* 计算的 SHA-256；
* ``signature`` —— HMAC-SHA256(服务密钥, 规范化载荷)。

签名与摘要都绑定公报的 *具体字节*：换一份文件（哪怕是“最新”文件）
摘要就变，旧凭件无法替任意新文件背书。本服务不提供也不承认
“latest 凭件”这类别名，验证永远按公报自带的 digest 做。
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime

from .time_utils import as_utc

SCHEMA_VERSION = "booking-bulletin/1"
SLOT_COLUMNS = ("room", "start", "end")
ALLOWED_COLUMNS = frozenset(SLOT_COLUMNS + ("notes",))


def _stamp(dt: datetime) -> str:
    """公报内时间一律用 RFC3339 UTC，避免本地挂钟歧义。"""
    return as_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Slot:
    """已约定的房位与时段（唯一能进受托配置的控制数据）。"""

    room: str
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if not self.room or not isinstance(self.room, str):
            raise ValueError("slot.room 必须是非空字符串")
        if self.end <= self.start:
            raise ValueError(f"时段 {self.room} 的结束必须晚于开始")

    def to_payload(self) -> dict:
        return {"room": self.room,
                "start": _stamp(self.start),
                "end": _stamp(self.end)}


@dataclass(frozen=True)
class DispatchEntry:
    """公报中的一条预约：控制字段在 slot 内，自由文字只在 notes。"""

    entry_id: str
    slot: Slot
    notes: str = ""

    def to_payload(self) -> dict:
        return {"entry_id": self.entry_id,
                "slot": self.slot.to_payload(),
                "notes": self.notes}


@dataclass(frozen=True)
class Bulletin:
    """一份已签发公报（信封 + 载荷）。"""

    payload: dict
    digest: str
    signature: str

    # -- 信封便利访问 ---------------------------------------------------
    @property
    def service_id(self) -> str:
        return self.payload["service_id"]

    @property
    def bulletin_id(self) -> str:
        return self.payload["bulletin_id"]

    @property
    def version(self) -> int:
        return int(self.payload["version"])

    @property
    def columns(self) -> tuple[str, ...]:
        return tuple(self.payload["columns"])

    def to_envelope(self) -> dict:
        """传输/存档形式：凭件与载荷同包，验证仍以 digest 为准。"""
        return {"digest": self.digest,
                "signature": self.signature,
                "payload": self.payload}

    def to_json(self) -> str:
        return json.dumps(self.to_envelope(), ensure_ascii=False,
                          sort_keys=True, indent=2)


def canonical_bytes(payload: dict) -> bytes:
    """规范化载荷字节：sort_keys + 无多余空白，摘要与签名都基于它。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def digest_payload(payload: dict) -> str:
    return hashlib.sha256(canonical_bytes(payload)).hexdigest()


class GazetteService:
    """预约发件服务。只签发，不接触收件方的批准登记。"""

    def __init__(self, service_id: str, hmac_key: bytes) -> None:
        if not service_id:
            raise ValueError("service_id 不能为空")
        if not isinstance(hmac_key, (bytes, bytearray)) or len(hmac_key) < 16:
            raise ValueError("HMAC 密钥至少 16 字节")
        self.service_id = service_id
        self._key = bytes(hmac_key)
        self._versions: dict[str, int] = {}

    # ------------------------------------------------------------------
    def issue(self, bulletin_id: str, entries: list[DispatchEntry],
              *, issued_at: datetime, columns: tuple[str, ...] | None = None
              ) -> Bulletin:
        """签发一份公报；同一 bulletin_id 再次签发即更正，version 递增。"""
        declared = tuple(columns) if columns is not None else (
            self._declare_columns(entries))
        self._validate_columns(declared)
        version = self._versions.get(bulletin_id, 0) + 1
        self._versions[bulletin_id] = version
        payload = {
            "schema": SCHEMA_VERSION,
            "service_id": self.service_id,
            "bulletin_id": bulletin_id,
            "version": version,
            "issued_at": _stamp(issued_at),
            "columns": list(declared),
            "entries": [e.to_payload() for e in entries],
        }
        return self._sign(payload)

    def _sign(self, payload: dict) -> Bulletin:
        digest = digest_payload(payload)
        signature = hmac.new(self._key, canonical_bytes(payload),
                             hashlib.sha256).hexdigest()
        return Bulletin(payload=payload, digest=digest, signature=signature)

    @staticmethod
    def _declare_columns(entries: list[DispatchEntry]) -> tuple[str, ...]:
        cols = set(SLOT_COLUMNS)
        if any(e.notes for e in entries):
            cols.add("notes")
        return tuple(sorted(cols))

    @staticmethod
    def _validate_columns(columns: tuple[str, ...]) -> None:
        unknown = [c for c in columns if c not in ALLOWED_COLUMNS]
        if unknown:
            raise ValueError(f"发件服务不登记未知栏目: {unknown}")
        missing = [c for c in SLOT_COLUMNS if c not in columns]
        if missing:
            raise ValueError(f"控制栏目缺失: {missing}")

    # ------------------------------------------------------------------
    def bulletin_from_engine(self, bulletin_id: str, world,
                             *, issued_at: datetime) -> Bulletin:
        """从 *确已办妥* 的房间占用生成匿名预约公报。

        数据只取房间名与 UTC 时段（与外借匿名窗口同一信息边界），
        不含当事人、标题等私人字段，因此导入窗口天然对齐真正办妥的约期。
        """
        entries: list[DispatchEntry] = []
        seen: set[tuple[str, str, str]] = set()
        for room_name in sorted(world.rooms):
            for start, end in world.engine.room_busy(room_name):
                key = (room_name, _stamp(start), _stamp(end))
                if key in seen:
                    continue
                seen.add(key)
                entries.append(DispatchEntry(
                    entry_id=f"occ-{len(entries) + 1:04d}",
                    slot=Slot(room_name, start, end)))
        return self.issue(bulletin_id, entries, issued_at=issued_at)
