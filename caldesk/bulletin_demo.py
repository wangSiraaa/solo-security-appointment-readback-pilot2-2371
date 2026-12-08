"""题面三段情节的可执行走查（供 ``python -m caldesk.cli bulletin`` 与测试共用）。

三幕：

1. **修正后的改期版本链**：在 ``build_world()`` 上精确复现 rebook.py 的
   两次合法改期，发版端把 v1→v2→v3 逐版签发成带链凭据；接收馆验签落地
   v3，确认公报只含第二次时间（11/5 16:00 本地），并由当班权限完成首笔
   合法接单。
2. **短时离线班次（选路线一：有限期可信基准 + 拒收更旧版本）**：换班前
   接管 v3 有限基准；离线期间只收到近两次公开版本 [v3,v4]，旧 v1/v2
   副本分别按 ``VERSION_RETIRED`` / ``VERSION_ROLLBACK`` 拒绝；旧版下
   签给顾客的 C-OLD-1 留档并照常兑现；基准期限过后新承诺被
   ``OFFLINE_BASELINE_EXPIRED`` 拦下；回联网拉到 v5，有效版单向推进。
3. **接班信任撤销**：同一有效包由接班发布者签署并先被接受；撤销其接班
   信任后，同一令牌在新同步端被拒为 ``SUCCESSOR_REVOKED``，原锚点
   发布者的包仍可受理。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from .bulletin import (
    BAD_SIGNATURE, BulletinAuthority, BulletinCredential, BulletinRejected,
    BulletinSlot, DutyGrant, DutyRoster, LocalCommitment, PublicBulletinFeed,
    SyncNode, TrustStore, TrustDelegation,
    REJECTION_CATALOG,
)
from .scenario import build_world
from .time_utils import local


@dataclass
class Event:
    stage: str
    label: str
    accepted: bool | None = None
    code: str | None = None
    detail: str = ""


@dataclass
class DemoReport:
    acts: list[dict] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    rejection_codes: dict[str, int] = field(default_factory=dict)
    final_state: dict = field(default_factory=dict)

    def record(self, stage: str, label: str, record=None,
               error: BulletinRejected | None = None) -> Event:
        if error is not None:
            ev = Event(stage, label, accepted=False, code=error.code,
                       detail=error.detail)
        elif record is not None:
            ev = Event(stage, label, accepted=record.accepted,
                       code=record.code, detail=record.detail)
        else:
            ev = Event(stage, label)
        self.events.append(ev)
        if ev.code and ev.code not in ("DUPLICATE_VERSION",):
            self.rejection_codes[ev.code] = self.rejection_codes.get(ev.code, 0) + 1
        return ev

    def try_order(self, stage: str, node: SyncNode, label: str, **kwargs):
        try:
            c = node.open_commitment(**kwargs)
            ev = Event(stage, label, accepted=True, code=None,
                       detail=f"已立承诺 {c.commitment_id}（基于 v{c.based_on_version}）")
        except BulletinRejected as exc:
            ev = Event(stage, label, accepted=False, code=exc.code,
                       detail=exc.detail)
        self.events.append(ev)
        if ev.code:
            self.rejection_codes[ev.code] = self.rejection_codes.get(ev.code, 0) + 1
        return ev


def _order_slot(room: str, year, month, day, hour, minute, duration_h=1):
    start = local(year, month, day, hour, minute)
    return BulletinSlot(room, start, start + timedelta(hours=duration_h))


def run_rebook_act(report: DemoReport) -> dict:
    """第一幕：rebook 情节 + 签名版本链 + 首笔合法接单。"""
    stage = "第一幕·改期版本链"
    world = build_world()
    cal = "shared-room-bulletin"
    secret = b"pub-north-secret-2470"
    auth = BulletinAuthority(cal, "pub-north", "k-north-1", secret,
                             feed=PublicBulletinFeed(2))
    rid = local(2026, 11, 18, 10, 0)
    first = local(2026, 11, 4, 16, 0)
    second = local(2026, 11, 5, 16, 0)

    v1 = auth.publish_segments(world.lender.build_segments(),
                               issued_at=local(2026, 11, 1, 9, 0))
    report.record(stage, "v1 原始日历签发（第二次改期前）",
                  _rec(auth, v1))
    world.engine.reschedule_instance("north-biweekly", rid, first, None)
    v2 = auth.publish_segments(world.lender.build_segments(),
                               issued_at=local(2026, 11, 1, 9, 10))
    report.record(stage, "第一次合法改期回条签署 → v2", _rec(auth, v2))
    receipt2 = world.engine.reschedule_instance(
        "north-biweekly", rid, second, None)
    assert receipt2.new_start == second
    v3 = auth.publish_segments(world.lender.build_segments(),
                               issued_at=local(2026, 11, 1, 9, 20),
                               retire=[1])
    report.record(stage, "第二次合法改期回条签署 → v3（明确停止承认 v1）",
                  _rec(auth, v3))

    trust = (TrustStore()
              .register_key("pub-north", "k-north-1", secret)
              .add_anchor("pub-north", cal))
    roster = DutyRoster([DutyGrant(
        "duty-nan", cal, local(2026, 11, 1, 8, 0), local(2026, 11, 30, 18, 0),
        frozenset({"接待室A", "接待室B", "无障碍接待室"}))])
    node = SyncNode(trust, roster, calendar_id=cal)
    for cred, when in ((v1, local(2026, 11, 1, 9, 1)),
                       (v2, local(2026, 11, 1, 9, 11)),
                       (v3, local(2026, 11, 1, 9, 21))):
        rec = node.try_receive(cred.to_token(), when)
        report.record(stage, f"接收并独立核验 {cred.credential_id}", rec)

    eff = node.current()
    corrected = ("接待室B", "2026-11-05T21:00:00Z", "2026-11-05T22:00:00Z")
    expired_first = ("接待室B", "2026-11-04T21:00:00Z", "2026-11-04T22:00:00Z")
    state = {
        "effective_version": node.effective_version,
        "chain_history": [c.version for c in node.history()],
        "corrected_time_published": corrected in eff.slot_keys(),
        "first_time_still_published": expired_first in eff.slot_keys(),
        "second_receipt": receipt2.receipt_id,
    }
    assert state["corrected_time_published"], "v3 必须含第二次改期时间"
    assert not state["first_time_still_published"], "v3 不得再含第一次时间"

    legal_slot = _order_slot("接待室B", 2026, 11, 5, 16, 0)
    report.try_order(
        stage, node, "首笔合法接单：当班接待按 v3 的 11/5 16:00 立约",
        customer_ref="顾客甲（南馆本地档案，不进公报）", slot=legal_slot,
        officer_id="duty-nan", moment=local(2026, 11, 1, 9, 30),
        note="第二次改期后的现行时间")
    state["first_commitment"] = node.commitments[-1].commitment_id
    report.acts.append({"name": "改期版本链与首笔接单", **state})
    return state


def _rec(auth: BulletinAuthority, cred: BulletinCredential):
    """发版端本地签发记录（仅用于事件流展示）。"""
    from .bulletin import InboundRecord
    return InboundRecord(moment=cred.issued_at, direction="ISSUE",
                         version=cred.version, publisher_id=cred.publisher_id,
                         credential_id=cred.credential_id, accepted=True,
                         code=None, detail=f"链尖 {cred.chain_digest[:12]}…")


def run_offline_act(report: DemoReport) -> dict:
    """第二幕：短时离线班次，路线一（有限期可信基准 + 拒收更旧版）。"""
    stage = "第二幕·离线班次（有限基准路线）"
    cal = "offline-shift-bulletin"
    secret = b"offline-publisher-secret-2470"
    auth = BulletinAuthority(cal, "pub-north", "k-north-1", secret,
                             feed=PublicBulletinFeed(2))

    s_stable = _order_slot("合成房位甲", 2026, 11, 10, 10, 0)
    s_orig = _order_slot("合成房位乙", 2026, 11, 18, 10, 0)
    s_move1 = _order_slot("合成房位乙", 2026, 11, 4, 16, 0)
    s_move2 = _order_slot("合成房位乙", 2026, 11, 5, 16, 0)
    s_new = _order_slot("合成房位甲", 2026, 11, 12, 14, 0)
    s_reconn = _order_slot("合成房位丙", 2026, 11, 13, 9, 0)
    # 给槽位补稳定标识
    s_stable = BulletinSlot(s_stable.room, s_stable.start, s_stable.end, "SLOT-STABLE")
    s_orig = BulletinSlot(s_orig.room, s_orig.start, s_orig.end, "SLOT-ORIG")
    s_move1 = BulletinSlot(s_move1.room, s_move1.start, s_move1.end, "SLOT-MOVE1")
    s_move2 = BulletinSlot(s_move2.room, s_move2.start, s_move2.end, "SLOT-MOVE2")
    s_new = BulletinSlot(s_new.room, s_new.start, s_new.end, "SLOT-NEW")
    s_reconn = BulletinSlot(s_reconn.room, s_reconn.start, s_reconn.end, "SLOT-RECONNECT")

    v1 = auth.publish([s_stable, s_orig], issued_at=local(2026, 11, 1, 9, 0))
    v2 = auth.publish([s_stable, s_move1], issued_at=local(2026, 11, 1, 14, 10))
    v3 = auth.publish([s_stable, s_move2], issued_at=local(2026, 11, 1, 15, 10),
                       authority_until=local(2026, 11, 2, 12, 0), retire=[1])
    v4 = auth.publish([s_stable, s_move2, s_new],
                       issued_at=local(2026, 11, 2, 9, 50),
                       authority_until=local(2026, 11, 2, 13, 0))
    v5 = auth.publish([s_stable, s_move2, s_new, s_reconn],
                       issued_at=local(2026, 11, 2, 13, 40),
                       authority_until=local(2026, 11, 3, 18, 0))

    trust = (TrustStore()
              .register_key("pub-north", "k-north-1", secret)
              .add_anchor("pub-north", cal))
    roster = DutyRoster([DutyGrant(
        "duty-nan", cal, local(2026, 11, 2, 0, 0), local(2026, 11, 2, 23, 59),
        frozenset({"合成房位甲", "合成房位乙", "合成房位丙"}))])
    node = SyncNode(trust, roster, calendar_id=cal)

    # 换班前 07:55：带走 v3 有限期可信基准（期限 = 本班结束 12:00）
    node.adopt_baseline(v3, until=local(2026, 11, 2, 12, 0),
                        moment=local(2026, 11, 2, 7, 55))
    report.record(stage, "换班前接管 v3 有限期可信基准（至 12:00）",
                  node.inbox[-1])

    # 旧版 v1 下已给顾客 A 签过的可兑现事项：馆内本地台账，跨同步会话保留
    old_commit = LocalCommitment(
        "C-OLD-1", cal, based_on_version=1,
        source_chain_digest=v1.chain_digest, slot=s_stable,
        customer_ref="顾客A（馆内私人档案）", officer_id="duty-lin",
        created_at=local(2026, 11, 1, 10, 0),
        note="v1 旧版公报期签署；公报退役不影响兑现")
    node.commitments.append(old_commit)
    report.events.append(Event(stage, "登记旧版下已签的顾客事项 C-OLD-1（留档可兑现）",
                               accepted=True, detail="based_on_version=1"))

    # 10:00 离线送达：公开窗口只有近两次 [v3, v4]
    rec = node.try_receive(v3.to_token(), local(2026, 11, 2, 10, 0))
    report.record(stage, "离线送达近两次公开版本之一：v3（基准同包，幂等）", rec)
    rec = node.try_receive(v4.to_token(), local(2026, 11, 2, 10, 0))
    report.record(stage, "离线送达近两次公开版本之一：v4（链衔接，落地推进）", rec)

    # 10:10/10:11 共享目录里的更旧副本
    rec = node.try_receive(v1.to_token(), local(2026, 11, 2, 10, 10))
    report.record(stage, "收到更旧的 v1 副本（发布方已点名停止承认）", rec)
    rec = node.try_receive(v2.to_token(), local(2026, 11, 2, 10, 11))
    report.record(stage, "收到更旧的 v2 副本（低于已确认高水位）", rec)

    # 10:30 离线合法接单：按现行 v4 的新时段 S_NEW
    report.try_order(
        stage, node, "离线接单 C-NEW-1：按 v4 新增 11/12 14:00 合成房位甲",
        customer_ref="顾客B（馆内私人档案）", slot=s_new,
        officer_id="duty-nan", moment=local(2026, 11, 2, 10, 30))

    # 10:31 想按第一次改期的过期时间开新承诺 → 拒绝
    report.try_order(
        stage, node, "试图按第一次改期时间 11/4 16:00 开新承诺",
        customer_ref="顾客C", slot=s_move1,
        officer_id="duty-nan", moment=local(2026, 11, 2, 10, 31))

    # 10:32 非当班人员
    report.try_order(
        stage, node, "非当班接待 duty-out 接单",
        customer_ref="顾客D", slot=s_new,
        officer_id="duty-out", moment=local(2026, 11, 2, 10, 32))

    # 11:30 顾客 A 兑现旧版事项 → 成功，历史承诺状态可查
    try:
        redeemed = node.redeem_commitment("C-OLD-1", local(2026, 11, 2, 11, 30))
        report.events.append(Event(
            stage, "顾客A 兑现旧版事项 C-OLD-1", accepted=True,
            detail=f"状态 {redeemed.status}；仍可在承诺台账按 v1 来源查得"))
    except BulletinRejected as exc:
        report.record(stage, "顾客A 兑现 C-OLD-1", error=exc)

    # 12:05 基准期限已过（班次 12:00 结束）→ 新承诺被有限基准拦下
    report.try_order(
        stage, node, "12:05 基准期限过后仍想离线开新承诺",
        customer_ref="顾客E", slot=s_stable,
        officer_id="duty-nan", moment=local(2026, 11, 2, 12, 5))

    # 14:00 回联网：清除离线期限，拉取现行公开窗口 [v4, v5]
    node.reconnect(local(2026, 11, 2, 14, 0))
    rec = node.try_receive(v4.to_token(), local(2026, 11, 2, 14, 0))
    report.record(stage, "回联网后同步 v4（已在离线落地，幂等）", rec)
    rec = node.try_receive(v5.to_token(), local(2026, 11, 2, 14, 0))
    report.record(stage, "回联网后取得可确认现行版 v5，有效版单向推进", rec)

    # 14:05 联网后合法接单
    report.try_order(
        stage, node, "回联网后接单 C-RECON-1：按 v5 的 11/13 09:00 合成房位丙",
        customer_ref="顾客F（馆内私人档案）", slot=s_reconn,
        officer_id="duty-nan", moment=local(2026, 11, 2, 14, 5))

    # 14:10 迟到的旧包再次冲击，状态不动
    rec = node.try_receive(v1.to_token(), local(2026, 11, 2, 14, 10))
    report.record(stage, "联网后迟到的 v1 再次送达", rec)
    rec = node.try_receive(v2.to_token(), local(2026, 11, 2, 14, 11))
    report.record(stage, "联网后迟到的 v2 再次送达", rec)
    rec = node.try_receive(v3.to_token(), local(2026, 11, 2, 14, 12))
    report.record(stage, "联网后迟到的基准 v3 再次送达（同包幂等）", rec)

    final = {
        "chosen_path": "路线一：换班前带走有限期可信基准并拒收更旧版本",
        "publisher_chain": [c.version for c in auth.credentials],
        "node_history_versions": [c.version for c in node.history()],
        "effective_version": node.effective_version,
        "commitments": [
            {"id": c.commitment_id, "based_on_version": c.based_on_version,
             "status": c.status, "customer": c.customer_ref}
            for c in node.commitments],
        "old_commitment_redeemable":
            next(c for c in node.commitments if c.commitment_id == "C-OLD-1").status
            == "REDEEMED",
        "feed_window_at_shift": [c.version for c in [v3, v4]],
        "feed_window_after_reconnect": [c.version for c in auth.feed.latest()],
    }
    report.acts.append({"name": "离线班次路线一", **final})
    return final


def run_succession_act(report: DemoReport) -> dict:
    """第三幕：固定相同有效包，撤销一位发布者的接班信任。"""
    stage = "第三幕·接班信任撤销"
    cal = "succession-trust-bulletin"
    old_secret = b"old-publisher-secret-2470"
    new_secret = b"new-publisher-secret-2470"
    slots = [_order_slot("合成房位丙", 2026, 11, 20, 10, 0)]

    old_auth = BulletinAuthority(cal, "pub-old", "k-old", old_secret)
    cred_old = old_auth.publish(slots, issued_at=local(2026, 11, 3, 9, 0))
    delegation = old_auth.delegate_succession(
        "pub-new", "k-new", [cal], issued_at=local(2026, 11, 3, 9, 1))
    report.events.append(Event(
        stage, "前任发布者签署接班委托（可独立核验）", accepted=True,
        detail=f"委托 {delegation.delegation_id}"))

    new_auth = BulletinAuthority(cal, "pub-new", "k-new", new_secret)
    cred_new = new_auth.publish(slots, issued_at=local(2026, 11, 3, 9, 2))
    token_fixed = cred_new.to_token()  # “固定相同有效包”：此后反复使用同一令牌

    trust = TrustStore()
    trust.register_key("pub-old", "k-old", old_secret).add_anchor("pub-old", cal)
    trust.register_key("pub-new", "k-new", new_secret)
    grant = trust.accept_delegation(delegation, moment=local(2026, 11, 3, 9, 2))
    report.events.append(Event(
        stage, "接收端核验委托并建立 pub-old → pub-new 接班信任",
        accepted=grant.active, detail=f"范围 {sorted(grant.calendar_ids)}"))

    node_ok = SyncNode(trust, DutyRoster(), calendar_id=cal)
    rec = node_ok.try_receive(token_fixed, local(2026, 11, 3, 9, 3))
    report.record(stage, "撤销前：接班发布者的同一有效包被接受", rec)

    signature_still_valid = BulletinCredential.parse_token(
        token_fixed).verify_signature(new_secret)
    assert signature_still_valid, "令牌签名本身必须仍可核验"

    trust.revoke_succession("pub-new", reason="接班信任范围调整，撤销 pub-new")
    report.events.append(Event(
        stage, "接收端撤销 pub-new 的接班信任", accepted=True,
        detail="TrustStore.revoke_succession(pub-new)"))

    node_revoked = SyncNode(trust, DutyRoster(), calendar_id=cal)
    rec_rev = node_revoked.try_receive(token_fixed, local(2026, 11, 3, 9, 4))
    report.record(stage, "撤销后：同一固定包在全新同步端被拒", rec_rev)
    revoked_state = node_revoked.effective_version

    node_old = SyncNode(trust, DutyRoster(), calendar_id=cal)
    rec_old = node_old.try_receive(cred_old.to_token(), local(2026, 11, 3, 9, 5))
    report.record(stage, "对照：原锚点 pub-old 签发的包仍被接受", rec_old)

    delegation_ok = TrustDelegation.parse_token(
        delegation.to_token()).verify(old_secret)
    final = {
        "fixed_token_signature_still_valid": signature_still_valid,
        "delegation_token_independently_verifiable": delegation_ok,
        "accepted_before_revocation_version": node_ok.effective_version,
        "rejected_after_revocation_code": rec_rev.code,
        "revoked_node_effective_version": revoked_state,
        "old_anchor_still_accepted_version": node_old.effective_version,
    }
    report.acts.append({"name": "接班信任撤销", **final})
    return final


def run_rejection_drill(report: DemoReport) -> dict:
    """第四幕（速查）：把其余拒绝类别各触发一次，证明分类可判定。"""
    stage = "附·拒绝类别速查"
    cal = "rejection-drill"
    secret = b"drill-secret"
    trust = TrustStore().register_key("pub", "k", secret).add_anchor("pub", cal)
    roster = DutyRoster([DutyGrant("duty", cal, local(2026, 11, 1, 0, 0),
                                   local(2026, 11, 30, 23, 59),
                                   frozenset({"房"}))])
    node = SyncNode(trust, roster, calendar_id=cal)
    auth = BulletinAuthority(cal, "pub", "k", secret)
    slot = _order_slot("房", 2026, 11, 20, 10, 0)
    cred = auth.publish([slot], issued_at=local(2026, 11, 1, 9, 0),
                        authority_until=local(2026, 11, 2, 9, 0))
    node.try_receive(cred.to_token(), local(2026, 11, 1, 9, 1))

    # 篡改 → BAD_SIGNATURE
    tampered = cred.to_token().replace("2026-11-20T15:00:00Z",
                                       "2026-11-21T15:00:00Z")
    report.record(stage, "篡改令牌时段", node.try_receive(tampered,
                                                         local(2026, 11, 1, 9, 0)))
    # 未知发布人 → UNKNOWN_PUBLISHER
    other = BulletinAuthority(cal, "pub-ghost", "k", b"other")
    c_ghost = other.publish([slot], issued_at=local(2026, 11, 1, 9, 0))
    ghost_node = SyncNode(TrustStore(), roster, calendar_id=cal)
    report.record(stage, "未登记发布人", ghost_node.try_receive(c_ghost))
    # 已登记密钥但无信任 → PUBLISHER_NOT_TRUSTED
    t2 = TrustStore().register_key("pub-stranger", "k", b"x")
    stranger = BulletinAuthority(cal, "pub-stranger", "k", b"x")
    c_stranger = stranger.publish([slot], issued_at=local(2026, 11, 1, 9, 0))
    report.record(stage, "发布人不在信任范围",
                  SyncNode(t2, roster, calendar_id=cal).try_receive(c_stranger))
    # 范围不符 → SCOPE_NOT_TRUSTED
    t3 = TrustStore().register_key("pub", "k", secret).add_anchor("pub", "other-cal")
    report.record(stage, "公报范围不在授权内",
                  SyncNode(t3, roster, calendar_id=cal).try_receive(cred))
    # 跳版 → CHAIN_BROKEN：新节点直接收 v2（其前驱是 v1 链尖）
    v2 = auth.publish([slot], issued_at=local(2026, 11, 1, 10, 0))
    fresh = SyncNode(trust, roster, calendar_id=cal)
    report.record(stage, "空链直接收 v2（跳号）", fresh.try_receive(v2))
    # 同版本不同内容 → VERSION_CONFLICT
    auth2 = BulletinAuthority(cal, "pub", "k", secret)  # 同密钥、新实例从 v1 开始
    other_slot = _order_slot("房", 2026, 11, 21, 10, 0)
    c_conflict = auth2.publish([other_slot], issued_at=local(2026, 11, 1, 9, 0))
    report.record(stage, "同版本号不同包", node.try_receive(c_conflict))
    # 权威时间窗过期 → 接单拒绝
    report.try_order(stage, node, "凭据权威有效期过后接单",
                     customer_ref="顾客", slot=slot, officer_id="duty",
                     moment=local(2026, 11, 3, 9, 0))
    # 重复占段 → SLOT_ALREADY_COMMITTED
    node.open_commitment(customer_ref="顾客1", slot=slot, officer_id="duty",
                         moment=local(2026, 11, 1, 9, 2))
    report.try_order(stage, node, "同一房位时段第二次立约",
                     customer_ref="顾客2", slot=slot, officer_id="duty",
                     moment=local(2026, 11, 1, 9, 3))
    # 重复兑现 → COMMITMENT_ALREADY_REDEEMED
    cid = node.commitments[0].commitment_id
    node.redeem_commitment(cid, local(2026, 11, 1, 12, 0))
    try:
        node.redeem_commitment(cid, local(2026, 11, 1, 13, 0))
        ev = Event(stage, "重复兑现同一承诺", accepted=True)
    except BulletinRejected as exc:
        ev = Event(stage, "重复兑现同一承诺", accepted=False, code=exc.code,
                   detail=exc.detail)
    report.events.append(ev)
    report.rejection_codes[ev.code] = report.rejection_codes.get(ev.code, 0) + 1
    return {"codes_drilled": sorted(report.rejection_codes)}


def run_bulletin_demo() -> DemoReport:
    report = DemoReport()
    run_rebook_act(report)
    run_offline_act(report)
    run_succession_act(report)
    run_rejection_drill(report)
    report.final_state = {
        "observed_rejection_codes": sorted(report.rejection_codes),
        "catalog_size": len(REJECTION_CATALOG),
    }
    return report


def format_report(report: DemoReport) -> str:
    lines: list[str] = []
    lines.append("=" * 72)
    lines.append("忙闲公报：签名凭据 · 连续版本链 · 离线同步走查")
    lines.append("=" * 72)
    for act in report.acts:
        lines.append("")
        lines.append(f"【{act['name']}】")
        for k, v in act.items():
            if k == "name":
                continue
            lines.append(f"  - {k}: {v}")
    lines.append("")
    lines.append("-" * 72)
    lines.append("事件流（✓ 接受/幂等，✗ 拒绝类别）")
    lines.append("-" * 72)
    for ev in report.events:
        if ev.accepted is True:
            mark = "✓"
            tail = ev.code or "ACCEPT"
        elif ev.accepted is False:
            mark = "✗"
            tail = ev.code or "REJECT"
        else:
            mark = "·"
            tail = ""
        lines.append(f"[{mark}] {ev.stage} | {ev.label}")
        lines.append(f"      -> {tail} {ev.detail}")
    lines.append("")
    lines.append("-" * 72)
    lines.append("本次走查实际触发的拒绝类别：")
    for code in sorted(report.rejection_codes):
        label, desc = REJECTION_CATALOG.get(code, (code, ""))
        lines.append(f"  {code:32s} ×{report.rejection_codes[code]}  {label}：{desc}")
    lines.append("")
    lines.append("设计结论：")
    lines.append("  1. 第二次合法改期后的时间由版本链最新版绑定签名发布，旧改期不再回退；")
    lines.append("  2. 接收端独立验签 + 信任范围 + 版本高水位/退役清单 + 当班权限四重闸门；")
    lines.append("  3. 离线选路线一：有限期基准兜底接单，更旧版本一律拒收，旧承诺留档可兑现；")
    lines.append("  4. 回联网后只追加新版本，有效版单向推进；接班信任可单独撤销，同包即拒。")
    return "\n".join(lines)
