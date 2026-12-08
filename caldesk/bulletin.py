"""忙闲公报的签发凭据、连续版本链与接收方同步端。

题面把“公报”限定为**只含合成房位与时间段**的匿名包；本模块在其上补齐
可离线核验的版本治理：

发版端（:class:`BulletinAuthority`）每次实际发布都签发一张
:class:`BulletinCredential`，凭据绑定：

* 本次实际发布时刻 ``issued_at`` 与内容覆盖时间窗
  （``coverage_start/end``，以及可选的权威有效期 ``authority_until``）；
* 单调递增的 ``version`` 与连续来源（``prev_digest`` 指向上一版的
  ``chain_digest``，本版 ``chain_digest`` 又对“前驱链摘要 + 规范声明”
  取哈希），形成只能向前追加、不能改写的版本链；
* 发布方**明确停止承认**的旧版清单 ``retired_versions``；
* HMAC-SHA256 签名（标准库实现），接收方持信任发布人密钥即可独立核验，
  不需要回连发版端。

接收馆同步端（:class:`SyncNode`）另外持有三样东西：

* :class:`TrustStore` —— 信任发布人范围（直接锚点 + 接班委托 + 撤销）；
* 已确认的版本下界 / 有效版本高水位（``effective_version`` 单向推进，
  外加离线换班前钉住的有限期基准）；
* :class:`DutyRoster` —— 当班接待权限（人、公报范围、房位、班次时间）。

落地规则见 :meth:`SyncNode.receive`；用公报作新承诺依据见
:meth:`SyncNode.open_commitment`；旧版下已签给顾客的事项是馆内本地
承诺（:class:`LocalCommitment`），不随公报版本退役而失效，
:meth:`SyncNode.redeem_commitment` 始终可兑现、历史始终可查。

拒绝类别统一为 :data:`REJECTION_CATALOG` 中的稳定代码，
:class:`BulletinRejected.code` 可直接断言。
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import datetime

from .time_utils import UTC, as_utc

# ---------------------------------------------------------------------------
# 拒绝类别（稳定代码 + 中文说明）
# ---------------------------------------------------------------------------

BAD_SIGNATURE = "BAD_SIGNATURE"                       # 凭据签名核验失败/内容被改
UNKNOWN_PUBLISHER = "UNKNOWN_PUBLISHER"               # 没有该发布人密钥
PUBLISHER_NOT_TRUSTED = "PUBLISHER_NOT_TRUSTED"       # 发布人不在信任范围
PUBLISHER_REVOKED = "PUBLISHER_REVOKED"               # 发布人锚点已撤销
SUCCESSOR_REVOKED = "SUCCESSOR_REVOKED"               # 接班信任已被撤销
SCOPE_NOT_TRUSTED = "SCOPE_NOT_TRUSTED"               # 发布范围不覆盖该公报
VERSION_ROLLBACK = "VERSION_ROLLBACK"                 # 版本低于已确认高水位
VERSION_RETIRED = "VERSION_RETIRED"                   # 旧版被发布方明确停止承认
VERSION_CONFLICT = "VERSION_CONFLICT"                 # 同版本号不同内容
CHAIN_BROKEN = "CHAIN_BROKEN"                         # 连续来源断裂/跳版
CREDENTIAL_AUTHORITY_EXPIRED = "CREDENTIAL_AUTHORITY_EXPIRED"  # 凭据权威时间窗已过
OFFLINE_BASELINE_EXPIRED = "OFFLINE_BASELINE_EXPIRED"        # 离线有限基准期限已过
DUTY_NOT_AUTHORIZED = "DUTY_NOT_AUTHORIZED"           # 当班接待权限不足
SLOT_NOT_IN_BULLETIN = "SLOT_NOT_IN_BULLETIN"         # 时段不在现行公报包内
SLOT_ALREADY_COMMITTED = "SLOT_ALREADY_COMMITTED"     # 该房位时段已立承诺
COMMITMENT_NOT_FOUND = "COMMITMENT_NOT_FOUND"
COMMITMENT_ALREADY_REDEEMED = "COMMITMENT_ALREADY_REDEEMED"

# 重复送达（幂等接受），不是拒绝
DUPLICATE_VERSION = "DUPLICATE_VERSION"

REJECTION_CATALOG: dict[str, tuple[str, str]] = {
    BAD_SIGNATURE: ("签名无效", "HMAC 签名与声明内容不符，凭据被篡改或密钥不匹配"),
    UNKNOWN_PUBLISHER: ("未知发布人", "同步端未登记该发布人/密钥标识的核验材料"),
    PUBLISHER_NOT_TRUSTED: ("发布人不受信任", "该发布人既非信任锚点，也无有效接班委托"),
    PUBLISHER_REVOKED: ("发布人已撤销", "信任名册中该发布人已被明确撤销"),
    SUCCESSOR_REVOKED: ("接班信任已撤销", "接班发布人的委托信任被接收馆撤销，同包不再受理"),
    SCOPE_NOT_TRUSTED: ("范围越权", "发布人被信任的公报范围不包含本公报标识"),
    VERSION_ROLLBACK: ("版本回退", "凭据版本低于同步端曾确认的有效版本，禁止退回过期版"),
    VERSION_RETIRED: ("旧版已停止承认", "该版本在发布方明确的退役清单中，不得作新承诺依据"),
    VERSION_CONFLICT: ("同版本冲突", "同一版本号出现了不同链摘要/签名的包"),
    CHAIN_BROKEN: ("版本链断裂", "前驱摘要不衔接或版本跳号，连续来源无法核验"),
    CREDENTIAL_AUTHORITY_EXPIRED: ("凭据时间窗过期", "凭据绑定的权威有效期已过，不能再作新承诺依据"),
    OFFLINE_BASELINE_EXPIRED: ("离线基准过期", "换班前带走的有限期可信基准已到截止时刻"),
    DUTY_NOT_AUTHORIZED: ("无当班权限", "经办人不在该公报范围/房位/班次时间的当班授权内"),
    SLOT_NOT_IN_BULLETIN: ("时段不在现行公报", "拟接单的房位时间段不属于当前有效版本包"),
    SLOT_ALREADY_COMMITTED: ("时段已被承诺", "同一合成房位时间段已有一张有效本地承诺"),
    COMMITMENT_NOT_FOUND: ("承诺不存在", "找不到该本地承诺编号"),
    COMMITMENT_ALREADY_REDEEMED: ("承诺已兑现", "该事项已经核销，不能重复兑现"),
}


class BulletinError(Exception):
    """公报子系统的基础异常。"""


class BulletinRejected(BulletinError):
    """凭据/接单被拒绝；``code`` 取本模块常量，可按类别断言。"""

    def __init__(self, code: str, detail: str = "", *, credential=None) -> None:
        self.code = code
        self.detail = detail or REJECTION_CATALOG.get(code, (code, ""))[1]
        self.credential = credential
        super().__init__(f"[{code}] {self.detail}")


# ---------------------------------------------------------------------------
# 规范序列化与时间
# ---------------------------------------------------------------------------

def canonical_json(obj) -> bytes:
    """两端一致的规范 JSON：键排序、无多余空白、UTF-8。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False).encode("utf-8")


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return as_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sign_hmac(secret: bytes, claims: dict) -> str:
    return hmac.new(secret, canonical_json(claims), hashlib.sha256).hexdigest()


def verify_hmac(secret: bytes, claims: dict, signature: str) -> bool:
    expected = sign_hmac(secret, claims)
    return hmac.compare_digest(expected, signature or "")


def as_secret(secret: str | bytes) -> bytes:
    return secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)


# ---------------------------------------------------------------------------
# 公报载荷：只含合成房位 + 时间段
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BulletinSlot:
    """公报中的一个匿名合成房位时间段（不含任何人名/主题）。"""

    room: str
    start: datetime
    end: datetime
    slot_id: str | None = None

    def claim(self) -> dict:
        return {"slot_id": self.slot_id, "room": self.room,
                "start": iso_utc(self.start), "end": iso_utc(self.end)}

    @classmethod
    def from_claim(cls, c: dict) -> "BulletinSlot":
        return cls(room=c["room"], start=parse_iso_utc(c["start"]),
                   end=parse_iso_utc(c["end"]), slot_id=c.get("slot_id"))

    def key(self) -> tuple[str, str, str]:
        return (self.room, iso_utc(self.start), iso_utc(self.end))

    @classmethod
    def from_segment(cls, seg: dict) -> "BulletinSlot":
        """从 :meth:`ExternalLender.build_segments` 的区段字典构造。"""
        return cls(room=seg["room"], start=seg["start"], end=seg["end"],
                   slot_id=seg.get("uid"))


# ---------------------------------------------------------------------------
# 签发凭据
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BulletinCredential:
    """一张可由接收方独立核验的公报签发凭据（含版本链绑定与签名）。"""

    credential_id: str
    calendar_id: str
    version: int
    publisher_id: str
    key_id: str
    issued_at: datetime
    authority_until: datetime | None
    coverage_start: datetime
    coverage_end: datetime
    slots: tuple[BulletinSlot, ...]
    retired_versions: tuple[int, ...]
    prev_digest: str | None
    payload_digest: str
    chain_digest: str
    signature: str

    # -- 序列化 -----------------------------------------------------------
    def core_claims(self) -> dict:
        """参与链摘要与签名的全部声明（``chain_digest`` 除外）。"""
        return {
            "credential_id": self.credential_id,
            "calendar_id": self.calendar_id,
            "version": self.version,
            "publisher_id": self.publisher_id,
            "key_id": self.key_id,
            "issued_at": iso_utc(self.issued_at),
            "authority_until": iso_utc(self.authority_until),
            "coverage_start": iso_utc(self.coverage_start),
            "coverage_end": iso_utc(self.coverage_end),
            "slots": [s.claim() for s in self.slots],
            "retired_versions": list(self.retired_versions),
            "prev_digest": self.prev_digest,
            "payload_digest": self.payload_digest,
        }

    def signed_claims(self) -> dict:
        claims = self.core_claims()
        claims["chain_digest"] = self.chain_digest
        return claims

    def envelope(self) -> dict:
        env = self.signed_claims()
        env["signature"] = self.signature
        return env

    def to_token(self) -> str:
        """序列化为可经本地共享介质传递的凭据令牌（规范 JSON）。"""
        return json.dumps(self.envelope(), sort_keys=True,
                          separators=(",", ":"), ensure_ascii=False)

    @classmethod
    def from_envelope(cls, env: dict) -> "BulletinCredential":
        slots = tuple(BulletinSlot.from_claim(c) for c in env["slots"])
        return cls(
            credential_id=env["credential_id"],
            calendar_id=env["calendar_id"],
            version=int(env["version"]),
            publisher_id=env["publisher_id"],
            key_id=env["key_id"],
            issued_at=parse_iso_utc(env["issued_at"]),
            authority_until=parse_iso_utc(env.get("authority_until")),
            coverage_start=parse_iso_utc(env["coverage_start"]),
            coverage_end=parse_iso_utc(env["coverage_end"]),
            slots=slots,
            retired_versions=tuple(int(v) for v in env.get("retired_versions", [])),
            prev_digest=env.get("prev_digest"),
            payload_digest=env["payload_digest"],
            chain_digest=env["chain_digest"],
            signature=env["signature"],
        )

    @classmethod
    def parse_token(cls, token: str) -> "BulletinCredential":
        return cls.from_envelope(json.loads(token))

    # -- 核验 -------------------------------------------------------------
    def verify_signature(self, secret: bytes) -> bool:
        return verify_hmac(secret, self.signed_claims(), self.signature)

    def verify_chain_binding(self) -> bool:
        """重算链摘要：chain = SHA256(前驱链摘要 || 核心声明摘要)。"""
        core_digest = sha256_hex(canonical_json(self.core_claims()))
        link = self.prev_digest or "GENESIS"
        expected = sha256_hex(link.encode("utf-8") + core_digest.encode("utf-8"))
        return hmac.compare_digest(expected, self.chain_digest)

    def slot_keys(self) -> set[tuple[str, str, str]]:
        return {s.key() for s in self.slots}


# ---------------------------------------------------------------------------
# 发版端
# ---------------------------------------------------------------------------

class PublicBulletinFeed:
    """发版端对外的公开版本窗：只保留最近 ``recent`` 个公开版本。

    离线合作馆送达时只能核对近两次公开版本，正对应这个窗口。
    """

    def __init__(self, recent: int = 2) -> None:
        self.recent = recent
        self._creds: list[BulletinCredential] = []

    def add(self, cred: BulletinCredential) -> None:
        self._creds.append(cred)
        self._creds.sort(key=lambda c: c.version)

    def latest(self, n: int | None = None) -> list[BulletinCredential]:
        n = self.recent if n is None else n
        return list(self._creds[-n:])

    def tokens(self, n: int | None = None) -> list[str]:
        return [c.to_token() for c in self.latest(n)]


@dataclass(frozen=True)
class SigningKey:
    publisher_id: str
    key_id: str
    secret: bytes


class BulletinAuthority:
    """公报发版端：维护版本号、链尖与退役清单，逐版签发凭据。"""

    def __init__(self, calendar_id: str, publisher_id: str, key_id: str,
                 secret: str | bytes, feed: PublicBulletinFeed | None = None) -> None:
        self.calendar_id = calendar_id
        self.signing_key = SigningKey(publisher_id, key_id, as_secret(secret))
        self.feed = feed
        self._version = 0
        self._tip: str | None = None
        self._retired: set[int] = set()
        self.credentials: list[BulletinCredential] = []
        self._cred_seq = 0

    @property
    def publisher_id(self) -> str:
        return self.signing_key.publisher_id

    @property
    def key_id(self) -> str:
        return self.signing_key.key_id

    def publish(self, slots, *, issued_at: datetime,
                authority_until: datetime | None = None,
                retire: tuple[int, ...] | list[int] = (),
                credential_id: str | None = None) -> BulletinCredential:
        """签发下一版。``slots`` 为 :class:`BulletinSlot` 可迭代对象。"""
        slots = tuple(slots)
        if not slots:
            raise BulletinError("公报包必须至少包含一个合成房位时间段")
        version = self._version + 1
        new_retired = set(self._retired)
        for old in retire:
            if not isinstance(old, int) or old >= version or old < 1:
                raise BulletinError(f"只能明确停止承认更早的版本，收到退役版本 {old!r}")
            new_retired.add(old)
        retired = tuple(sorted(new_retired))

        coverage_start = min(as_utc(s.start) for s in slots)
        coverage_end = max(as_utc(s.end) for s in slots)
        payload_core = {
            "calendar_id": self.calendar_id,
            "slots": [s.claim() for s in slots],
        }
        payload_digest = sha256_hex(canonical_json(payload_core))
        self._cred_seq += 1
        cred_id = credential_id or f"CRED-{self.calendar_id}-{version:04d}"

        core = {
            "credential_id": cred_id,
            "calendar_id": self.calendar_id,
            "version": version,
            "publisher_id": self.publisher_id,
            "key_id": self.key_id,
            "issued_at": iso_utc(issued_at),
            "authority_until": iso_utc(authority_until),
            "coverage_start": iso_utc(coverage_start),
            "coverage_end": iso_utc(coverage_end),
            "slots": [s.claim() for s in slots],
            "retired_versions": list(retired),
            "prev_digest": self._tip,
            "payload_digest": payload_digest,
        }
        core_digest = sha256_hex(canonical_json(core))
        chain_digest = sha256_hex(
            (self._tip or "GENESIS").encode("utf-8") + core_digest.encode("utf-8"))
        signed = {**core, "chain_digest": chain_digest}
        signature = sign_hmac(self.signing_key.secret, signed)
        cred = BulletinCredential.from_envelope({**signed, "signature": signature})

        self._version = version
        self._tip = chain_digest
        self._retired = new_retired
        self.credentials.append(cred)
        if self.feed is not None:
            self.feed.add(cred)
        return cred

    def publish_segments(self, segments: list[dict], *, issued_at: datetime,
                         authority_until: datetime | None = None,
                         retire=()) -> BulletinCredential:
        """直接从外借器 ``build_segments()`` 的匿名区段签发。"""
        return self.publish(
            [BulletinSlot.from_segment(g) for g in segments],
            issued_at=issued_at, authority_until=authority_until, retire=retire)

    def delegate_succession(self, successor_id: str, successor_key_id: str,
                            calendar_ids: tuple[str, ...] | list[str],
                            issued_at: datetime,
                            valid_until: datetime | None = None,
                            delegation_id: str | None = None) -> "TrustDelegation":
        """由本发布人（接班方的前任信任锚）签署一份接班委托凭据。"""
        return TrustDelegation.issue(
            delegation_id=delegation_id or f"DEL-{self.publisher_id}-{successor_id}",
            granter_id=self.publisher_id, granter_key_id=self.key_id,
            successor_id=successor_id, successor_key_id=successor_key_id,
            calendar_ids=tuple(calendar_ids), issued_at=issued_at,
            valid_until=valid_until, secret=self.signing_key.secret)


# ---------------------------------------------------------------------------
# 信任名册与接班委托
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TrustDelegation:
    """前任发布人签署的接班信任委托（接收方可独立核验）。"""

    delegation_id: str
    granter_id: str
    granter_key_id: str
    successor_id: str
    successor_key_id: str
    calendar_ids: tuple[str, ...]
    issued_at: datetime
    valid_until: datetime | None
    signature: str

    def claims(self) -> dict:
        return {
            "delegation_id": self.delegation_id,
            "granter_id": self.granter_id,
            "granter_key_id": self.granter_key_id,
            "successor_id": self.successor_id,
            "successor_key_id": self.successor_key_id,
            "calendar_ids": list(self.calendar_ids),
            "issued_at": iso_utc(self.issued_at),
            "valid_until": iso_utc(self.valid_until),
        }

    def signed_claims(self) -> dict:
        return self.claims()

    def to_token(self) -> str:
        env = {**self.claims(), "signature": self.signature}
        return json.dumps(env, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False)

    @classmethod
    def parse_token(cls, token: str) -> "TrustDelegation":
        env = json.loads(token)
        return cls(
            delegation_id=env["delegation_id"],
            granter_id=env["granter_id"],
            granter_key_id=env["granter_key_id"],
            successor_id=env["successor_id"],
            successor_key_id=env["successor_key_id"],
            calendar_ids=tuple(env["calendar_ids"]),
            issued_at=parse_iso_utc(env["issued_at"]),
            valid_until=parse_iso_utc(env.get("valid_until")),
            signature=env["signature"],
        )

    @classmethod
    def issue(cls, *, delegation_id: str, granter_id: str, granter_key_id: str,
               successor_id: str, successor_key_id: str, calendar_ids,
               issued_at: datetime, valid_until: datetime | None,
               secret: bytes) -> "TrustDelegation":
        provisional = cls(
            delegation_id=delegation_id, granter_id=granter_id,
            granter_key_id=granter_key_id, successor_id=successor_id,
            successor_key_id=successor_key_id, calendar_ids=tuple(calendar_ids),
            issued_at=issued_at, valid_until=valid_until, signature="")
        signature = sign_hmac(secret, provisional.claims())
        return cls(**{**provisional.__dict__, "signature": signature})

    def verify(self, granter_secret: bytes) -> bool:
        return verify_hmac(granter_secret, self.claims(), self.signature)


@dataclass
class SuccessionGrant:
    successor_id: str
    granter_id: str
    calendar_ids: frozenset[str]
    active: bool = True
    delegation: TrustDelegation | None = None
    revoked_reason: str = ""


class TrustStore:
    """接收馆同步端握有的信任发布人范围。

    * ``register_key`` 登记各发布人/密钥标识的核验材料（本地信任配置，
      与“接收方独立核验”对应）；
    * ``add_anchor`` 设立直接信任锚及其公报范围；
    * ``accept_delegation`` 核验前任签署的接班委托后建立接班信任；
    * ``revoke_succession`` / ``revoke_publisher`` 是接收馆的信任撤销动作。
    """

    def __init__(self) -> None:
        self.keys: dict[tuple[str, str], bytes] = {}
        self.anchors: dict[str, set[str]] = {}
        self.successions: dict[str, SuccessionGrant] = {}
        self.revoked_publishers: set[str] = set()

    def register_key(self, publisher_id: str, key_id: str,
                     secret: str | bytes) -> "TrustStore":
        self.keys[(publisher_id, key_id)] = as_secret(secret)
        return self

    def key_for(self, publisher_id: str, key_id: str) -> bytes | None:
        return self.keys.get((publisher_id, key_id))

    def add_anchor(self, publisher_id: str, *calendar_ids: str) -> "TrustStore":
        self.anchors[publisher_id] = set(calendar_ids)
        return self

    def grant_succession(self, successor_id: str, granter_id: str,
                         *calendar_ids: str,
                         delegation: TrustDelegation | None = None) -> SuccessionGrant:
        grant = SuccessionGrant(successor_id=successor_id, granter_id=granter_id,
                                calendar_ids=frozenset(calendar_ids),
                                delegation=delegation)
        self.successions[successor_id] = grant
        return grant

    def accept_delegation(self, delegation: TrustDelegation,
                         moment: datetime | None = None) -> SuccessionGrant:
        """独立核验接班委托签名、委托方锚点与有效期，通过后建立接班信任。"""
        secret = self.key_for(delegation.granter_id, delegation.granter_key_id)
        if secret is None or not delegation.verify(secret):
            raise BulletinRejected(BAD_SIGNATURE,
                                   f"接班委托 {delegation.delegation_id} 签名核验失败")
        if delegation.granter_id in self.revoked_publishers:
            raise BulletinRejected(PUBLISHER_REVOKED,
                                   f"委托方 {delegation.granter_id} 已被撤销")
        if delegation.granter_id not in self.anchors:
            raise BulletinRejected(PUBLISHER_NOT_TRUSTED,
                                   f"委托方 {delegation.granter_id} 不是信任锚点")
        anchor_scopes = self.anchors[delegation.granter_id]
        if not set(delegation.calendar_ids) <= anchor_scopes:
            raise BulletinRejected(SCOPE_NOT_TRUSTED,
                                   "接班委托范围超出前任发布人的信任范围")
        if delegation.valid_until is not None and moment is not None and \
                as_utc(moment) > as_utc(delegation.valid_until):
            raise BulletinRejected(CREDENTIAL_AUTHORITY_EXPIRED,
                                    "接班委托已过有效期")
        return self.grant_succession(
            delegation.successor_id, delegation.granter_id,
            *delegation.calendar_ids, delegation=delegation)

    def revoke_succession(self, successor_id: str, reason: str = "") -> None:
        """撤销一位发布者的接班信任（同一有效包此后即被拒）。"""
        grant = self.successions.get(successor_id)
        if grant is None:
            grant = SuccessionGrant(successor_id=successor_id, granter_id="",
                                    calendar_ids=frozenset())
            self.successions[successor_id] = grant
        grant.active = False
        grant.revoked_reason = reason or "接收馆撤销接班信任"

    def revoke_publisher(self, publisher_id: str, reason: str = "") -> None:
        self.revoked_publishers.add(publisher_id)
        for grant in self.successions.values():
            if grant.successor_id == publisher_id:
                grant.active = False
                grant.revoked_reason = reason or "发布人被撤销"

    def trust_code(self, cred: BulletinCredential) -> str | None:
        """返回信任层面的拒绝代码；``None`` 表示信任与范围通过。"""
        pid = cred.publisher_id
        if pid in self.revoked_publishers:
            return PUBLISHER_REVOKED
        grant = self.successions.get(pid)
        if grant is not None:
            if not grant.active:
                return SUCCESSOR_REVOKED
            if cred.calendar_id in grant.calendar_ids and \
                    grant.granter_id not in self.revoked_publishers:
                return None
            return SCOPE_NOT_TRUSTED
        if pid in self.anchors:
            if cred.calendar_id in self.anchors[pid]:
                return None
            return SCOPE_NOT_TRUSTED
        return PUBLISHER_NOT_TRUSTED


# ---------------------------------------------------------------------------
# 当班接待权限
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DutyGrant:
    """某位当班接待员在某时段对某公报范围/房位的接单权限。"""

    officer_id: str
    calendar_id: str
    start: datetime
    end: datetime
    room_names: frozenset[str] | None = None  # None = 范围内全部合成房位
    role: str = "当班接待"

    def covers(self, officer_id: str, calendar_id: str, room: str,
               moment: datetime) -> bool:
        if self.officer_id != officer_id or self.calendar_id != calendar_id:
            return False
        if self.room_names is not None and room not in self.room_names:
            return False
        m = as_utc(moment)
        return as_utc(self.start) <= m <= as_utc(self.end)


class DutyRoster:
    def __init__(self, grants: list[DutyGrant] | None = None) -> None:
        self.grants: list[DutyGrant] = list(grants or [])

    def add(self, grant: DutyGrant) -> "DutyRoster":
        self.grants.append(grant)
        return self

    def check(self, officer_id: str, calendar_id: str, room: str,
              moment: datetime) -> DutyGrant:
        for grant in self.grants:
            if grant.covers(officer_id, calendar_id, room, moment):
                return grant
        raise BulletinRejected(
            DUTY_NOT_AUTHORIZED,
            f"接待员 {officer_id} 在 {moment:%Y-%m-%d %H:%M} "
            f"无权受理 {calendar_id} / {room} 的新承诺")


# ---------------------------------------------------------------------------
# 馆内本地承诺（旧版下签给顾客、始终可兑现的事项）
# ---------------------------------------------------------------------------

@dataclass
class LocalCommitment:
    commitment_id: str
    calendar_id: str
    based_on_version: int
    source_chain_digest: str
    slot: BulletinSlot
    customer_ref: str          # 馆内私人标识，不进公报、不外发
    officer_id: str
    created_at: datetime
    status: str = "CONFIRMED"  # CONFIRMED | REDEEMED
    redeemed_at: datetime | None = None
    note: str = ""

    @property
    def redeemable(self) -> bool:
        return self.status == "CONFIRMED"


@dataclass
class InboundRecord:
    moment: datetime
    direction: str             # "RECEIVE"
    version: int | None
    publisher_id: str | None
    credential_id: str | None
    accepted: bool
    code: str | None
    detail: str = ""


# ---------------------------------------------------------------------------
# 接收馆同步端
# ---------------------------------------------------------------------------

@dataclass
class _CalendarState:
    effective_version: int = 0
    tip: str | None = None
    credentials: dict[int, BulletinCredential] = field(default_factory=dict)
    retired: set[int] = field(default_factory=set)
    baseline_version: int | None = None
    offline_deadline: datetime | None = None


class SyncNode:
    """接收馆的公报同步端：独立验签、按版本链单向落地、凭权限接单。"""

    def __init__(self, trust: TrustStore, roster: DutyRoster | None = None,
                 calendar_id: str | None = None) -> None:
        self.trust = trust
        self.roster = roster or DutyRoster()
        self.calendar_id = calendar_id
        self._states: dict[str, _CalendarState] = {}
        self.commitments: list[LocalCommitment] = []
        self.inbox: list[InboundRecord] = []
        self._commit_seq = 0

    def _state(self, calendar_id: str) -> _CalendarState:
        st = self._states.get(calendar_id)
        if st is None:
            st = _CalendarState()
            self._states[calendar_id] = st
        return st

    # -- 接收与核验 -------------------------------------------------------
    def receive_token(self, token: str, moment: datetime | None = None
                       ) -> BulletinCredential:
        return self.receive(BulletinCredential.parse_token(token), moment)

    def try_receive(self, credential_or_token,
                     moment: datetime | None = None) -> InboundRecord:
        """接收但不抛异常，返回入站记录（演示/测试按类别统计用）。

        :meth:`receive` 无论接受、幂等重复还是拒绝，都会追加一条
        :class:`InboundRecord`，这里只负责把异常转成记录返回。
        """
        cred = (BulletinCredential.parse_token(credential_or_token)
                if isinstance(credential_or_token, str)
                else credential_or_token)
        try:
            self.receive(cred, moment)
        except BulletinRejected:
            pass
        return self.inbox[-1]

    def receive(self, cred: BulletinCredential,
                moment: datetime | None = None) -> BulletinCredential:
        """独立核验并按版本链落地；任何一类不通过都抛
        :class:`BulletinRejected` 且不改变有效版本状态。"""
        record = InboundRecord(moment=moment or datetime.now(tz=UTC),
            direction="RECEIVE",
            version=cred.version, publisher_id=cred.publisher_id,
            credential_id=cred.credential_id, accepted=False, code=None)
        try:
            if self.calendar_id is not None and cred.calendar_id != self.calendar_id:
                raise BulletinRejected(SCOPE_NOT_TRUSTED,
                                       f"本同步端只服务 {self.calendar_id}，"
                                       f"收到 {cred.calendar_id}")
            self._authenticate(cred)
            st = self._state(cred.calendar_id)

            if cred.version in st.credentials:
                old = st.credentials[cred.version]
                if old.chain_digest == cred.chain_digest and \
                        old.signature == cred.signature:
                    record.accepted = True
                    record.code = DUPLICATE_VERSION
                    record.detail = "同一凭据重复送达，幂等忽略"
                    self.inbox.append(record)
                    return cred
                raise BulletinRejected(
                    VERSION_CONFLICT,
                    f"版本 {cred.version} 已落地且链摘要不同", credential=cred)

            # 明确退役优先于普通回退：发布方点名停止承认的旧版
            if cred.version in st.retired:
                raise BulletinRejected(
                    VERSION_RETIRED,
                    f"版本 {cred.version} 在发布方退役清单中，"
                    "不得作为新承诺依据", credential=cred)
            if cred.version < st.effective_version:
                raise BulletinRejected(
                    VERSION_ROLLBACK,
                    f"收到版本 {cred.version}，但已确认有效版本为 "
                    f"{st.effective_version}；有效版只单向推进", credential=cred)

            if st.effective_version > 0:
                if cred.version != st.effective_version + 1:
                    raise BulletinRejected(
                        CHAIN_BROKEN,
                        f"版本跳号：当前 {st.effective_version}，"
                        f"收到 {cred.version}", credential=cred)
                expected_prev = st.tip
                actual_prev = cred.prev_digest or "GENESIS"
                if actual_prev != (expected_prev or "GENESIS"):
                    raise BulletinRejected(
                        CHAIN_BROKEN,
                        "prev_digest 与同步端链尖不衔接", credential=cred)
            elif cred.version != 1 and cred.prev_digest is not None:
                # 全新节点只接受 genesis；带前驱的链应通过 adopt_baseline 接管
                raise BulletinRejected(
                    CHAIN_BROKEN,
                    f"空链只能从版本 1 开始，收到版本 {cred.version}",
                    credential=cred)

            # 落地：仅向版本链尾部追加，历史凭据原样保留可查
            st.credentials[cred.version] = cred
            st.effective_version = cred.version
            st.tip = cred.chain_digest
            st.retired.update(cred.retired_versions)
            record.accepted = True
            record.code = None
            record.detail = f"版本 {cred.version} 已落地"
            self.inbox.append(record)
            return cred
        except BulletinRejected as exc:
            record.code = exc.code
            record.detail = exc.detail
            self.inbox.append(record)
            raise

    def _authenticate(self, cred: BulletinCredential) -> None:
        secret = self.trust.key_for(cred.publisher_id, cred.key_id)
        if secret is None:
            raise BulletinRejected(
                UNKNOWN_PUBLISHER,
                f"未登记发布人 {cred.publisher_id}/{cred.key_id} 的核验密钥",
                credential=cred)
        if not cred.verify_signature(secret):
            raise BulletinRejected(BAD_SIGNATURE,
                                    f"凭据 {cred.credential_id} 签名核验失败",
                                    credential=cred)
        if not cred.verify_chain_binding():
            raise BulletinRejected(CHAIN_BROKEN,
                                   f"凭据 {cred.credential_id} 的链摘要重算不符",
                                   credential=cred)
        code = self.trust.trust_code(cred)
        if code is not None:
            raise BulletinRejected(code, credential=cred)

    # -- 离线基准 ---------------------------------------------------------
    def adopt_baseline(self, cred: BulletinCredential,
                       until: datetime | None = None,
                       moment: datetime | None = None) -> BulletinCredential:
        """换班前带走一份有限期可信基准：独立验签后直接作为链检查点接管。

        基准可以是链中任一已签发版本（不必是 genesis）；其后到达的新版本
        仍须与该基准的链尖衔接，保证单向推进。
        """
        self._authenticate(cred)
        st = self._state(cred.calendar_id)
        st.credentials[cred.version] = cred
        st.effective_version = max(st.effective_version, cred.version)
        st.tip = cred.chain_digest
        st.retired.update(cred.retired_versions)
        st.baseline_version = cred.version
        st.offline_deadline = until or cred.authority_until
        self.inbox.append(InboundRecord(
            moment=moment or cred.issued_at, direction="BASELINE",
            version=cred.version, publisher_id=cred.publisher_id,
            credential_id=cred.credential_id, accepted=True, code=None,
            detail=f"离线可信基准 v{cred.version}，期限至 "
                   f"{iso_utc(st.offline_deadline)}"))
        return cred

    def pin_offline_baseline(self, version: int, until: datetime,
                             calendar_id: str | None = None) -> None:
        """对已落地版本钉住离线接单截止时刻（换班动作）。"""
        cid = calendar_id or self.calendar_id
        if cid is None:
            raise BulletinError("pin_offline_baseline 需要明确 calendar_id")
        st = self._state(cid)
        if version not in st.credentials:
            raise BulletinError(f"基准版本 v{version} 尚未落地，不能钉住")
        st.baseline_version = version
        st.offline_deadline = until

    def reconnect(self, moment: datetime | None = None) -> None:
        """回联网：清除离线基准期限；之后同步仍按高水位单向推进。"""
        for st in self._states.values():
            st.offline_deadline = None

    # -- 查询（历史保持可查） ---------------------------------------------
    def current(self, calendar_id: str | None = None) -> BulletinCredential:
        cid = calendar_id or self.calendar_id or next(iter(self._states))
        st = self._state(cid)
        if st.effective_version == 0:
            raise BulletinError(f"公报 {cid} 尚无已接受版本")
        return st.credentials[st.effective_version]

    def history(self, calendar_id: str | None = None) -> list[BulletinCredential]:
        cid = calendar_id or self.calendar_id or next(iter(self._states))
        st = self._state(cid)
        return [st.credentials[v] for v in sorted(st.credentials)]

    def version(self, version: int, calendar_id: str | None = None
                ) -> BulletinCredential:
        cid = calendar_id or self.calendar_id or next(iter(self._states))
        return self._state(cid).credentials[version]

    @property
    def effective_version(self) -> int:
        if self.calendar_id is not None:
            return self._state(self.calendar_id).effective_version
        return max((st.effective_version for st in self._states.values()),
                   default=0)

    @property
    def retired_versions(self) -> set[int]:
        out: set[int] = set()
        for st in self._states.values():
            out |= st.retired
        return out

    # -- 离线/在线接单：用现行凭据落地新承诺 ------------------------------
    def open_commitment(self, *, customer_ref: str, slot: BulletinSlot,
                        officer_id: str, moment: datetime,
                        calendar_id: str | None = None,
                        commitment_id: str | None = None,
                        note: str = "") -> LocalCommitment:
        cid = calendar_id or self.calendar_id
        if cid is None:
            raise BulletinError("open_commitment 需要明确 calendar_id")
        st = self._state(cid)
        # 1) 当班接待权限（人/范围/房位/班次）
        self.roster.check(officer_id, cid, slot.room, moment)
        # 2) 必须存在已接受的现行版本
        eff = self.current(cid)
        # 3) 凭据绑定的权威时间窗（发布方给的有限期）
        if eff.authority_until is not None and \
                as_utc(moment) > as_utc(eff.authority_until):
            raise BulletinRejected(
                CREDENTIAL_AUTHORITY_EXPIRED,
                f"现行凭据 v{eff.version} 的权威有效期至 "
                f"{iso_utc(eff.authority_until)}", credential=eff)
        # 4) 换班前带走的离线基准期限
        if st.offline_deadline is not None and \
                as_utc(moment) > as_utc(st.offline_deadline):
            raise BulletinRejected(
                OFFLINE_BASELINE_EXPIRED,
                f"离线可信基准 v{st.baseline_version} 的接单期限至 "
                f"{iso_utc(st.offline_deadline)}；请回联网取得现行版",
                credential=eff)
        # 5) 时段必须逐字属于现行有效包（拒绝拿过期公报时段开新承诺）
        if slot.key() not in eff.slot_keys():
            stale = self._find_slot_in_history(cid, slot)
            hint = "该时段曾出现在旧版" if stale is not None else "该时段不在任何已签发包"
            raise BulletinRejected(
                SLOT_NOT_IN_BULLETIN,
                f"{slot.room} {iso_utc(slot.start)} 不在现行 v{eff.version} "
                f"包内（{hint}）；过期公报不得作为新承诺依据", credential=eff)
        # 6) 同一房位时间段不得重复立约
        for c in self.commitments:
            if c.calendar_id == cid and c.status == "CONFIRMED" and \
                    c.slot.key() == slot.key():
                raise BulletinRejected(
                    SLOT_ALREADY_COMMITTED,
                    f"该时段已有承诺 {c.commitment_id}", )
        self._commit_seq += 1
        commitment = LocalCommitment(
            commitment_id=commitment_id or f"C-{cid}-{self._commit_seq:04d}",
            calendar_id=cid, based_on_version=eff.version,
            source_chain_digest=eff.chain_digest, slot=slot,
            customer_ref=customer_ref, officer_id=officer_id,
            created_at=moment, note=note)
        self.commitments.append(commitment)
        return commitment

    def _find_slot_in_history(self, cid: str,
                              slot: BulletinSlot) -> int | None:
        key = slot.key()
        for cred in self.history(cid):
            if key in cred.slot_keys():
                return cred.version
        return None

    def redeem_commitment(self, commitment_id: str,
                          moment: datetime) -> LocalCommitment:
        """兑现旧版下签署的事项：与公报是否退役/推进无关，历史义务必兑现。"""
        for c in self.commitments:
            if c.commitment_id == commitment_id:
                if c.status == "REDEEMED":
                    raise BulletinRejected(
                        COMMITMENT_ALREADY_REDEEMED,
                        f"{commitment_id} 已于 {iso_utc(c.redeemed_at)} 兑现")
                c.status = "REDEEMED"
                c.redeemed_at = moment
                return c
        raise BulletinRejected(COMMITMENT_NOT_FOUND,
                               f"找不到承诺 {commitment_id}")

    def commitments_for_customer(self, customer_ref: str) -> list[LocalCommitment]:
        return [c for c in self.commitments if c.customer_ref == customer_ref]
