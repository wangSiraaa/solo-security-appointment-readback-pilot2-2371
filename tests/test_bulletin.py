"""公报签名凭据、版本链、信任接班、当班权限与离线路线的逐条验收。

对应题面第三、四段：

* 发版端绑定实际发布时间窗、连续版本来源与明确停止承认的旧版，
  凭据可由接收方独立核验；
* 同步端握信任发布人范围、曾确认最低版本与当班接待权限，
  落地新版本、拒绝过期公报、历史保持可查；
* 合法接单、接班信任撤销同包拒绝、离线有限基准路线与单向推进。
"""

import unittest
from datetime import timedelta

from caldesk.bulletin import (
    BAD_SIGNATURE, CHAIN_BROKEN, COMMITMENT_ALREADY_REDEEMED,
    CREDENTIAL_AUTHORITY_EXPIRED, DUTY_NOT_AUTHORIZED,
    OFFLINE_BASELINE_EXPIRED, PUBLISHER_NOT_TRUSTED, PUBLISHER_REVOKED,
    SCOPE_NOT_TRUSTED, SLOT_ALREADY_COMMITTED, SLOT_NOT_IN_BULLETIN,
    SUCCESSOR_REVOKED, UNKNOWN_PUBLISHER, VERSION_CONFLICT, VERSION_RETIRED,
    VERSION_ROLLBACK, BulletinAuthority, BulletinRejected, BulletinSlot,
    BulletinCredential, DutyGrant, DutyRoster, LocalCommitment,
    PublicBulletinFeed, SyncNode, TrustStore, TrustDelegation,
    canonical_json, sign_hmac,
)
from caldesk.bulletin_demo import run_bulletin_demo
from caldesk.ical import ICalendarReader, ICalendarWriter
from caldesk.scenario import FIXED_DTSTAMP, build_world
from caldesk.time_utils import as_utc, local

CAL = "test-bulletin"
SECRET = b"unit-test-publisher-secret"


def slot(room, m, d, h, mi, *, y=2026, dur=1, sid=None):
    start = local(y, m, d, h, mi)
    return BulletinSlot(room, start, start + timedelta(hours=dur), sid)


def make_authority(cal=CAL, pid="pub", kid="k1", secret=SECRET, feed=None):
    return BulletinAuthority(cal, pid, kid, secret, feed=feed)


def make_trust(*anchors, keys=(( "pub", "k1", SECRET),)):
    store = TrustStore()
    for pid, kid, sec in keys:
        store.register_key(pid, kid, sec)
    for cal in anchors:
        store.add_anchor("pub", cal)
    if not anchors:
        store.add_anchor("pub", CAL)
    return store


def make_node(trust=None, roster=None, cal=CAL):
    return SyncNode(trust or make_trust(CAL), roster or DutyRoster(),
                    calendar_id=cal)


class RebookFixTests(unittest.TestCase):
    """D2/D3 修复在 caldesk 层的直接验收（与 known_issues 脚本同情节）。"""

    def test_second_accepted_time_is_the_published_one(self):
        world = build_world()
        original = local(2026, 11, 18, 10, 0)
        first = local(2026, 11, 4, 16, 0)
        second = local(2026, 11, 5, 16, 0)

        def published_starts():
            exported = ICalendarReader().parse(world.lender.export())[0]
            relevant = {as_utc(t).strftime("%Y%m%dT%H%M%SZ")
                        for t in (first, second)}
            starts = []
            for event in exported["_children"]:
                if event["_name"] != "VEVENT":
                    continue
                props = {k: v for k, _, v in event["_props"]}
                if props.get("LOCATION") == "接待室B" and \
                        props.get("DTSTART") in relevant:
                    starts.append(props["DTSTART"])
            return starts

        world.engine.reschedule_instance("north-biweekly", original, first, None)
        self.assertEqual(published_starts(), ["20261104T210000Z"])
        receipt = world.engine.reschedule_instance(
            "north-biweekly", original, second, None)
        self.assertEqual(receipt.new_start, second)
        self.assertEqual(published_starts(), ["20261105T210000Z"])

        # 两次例外都留在版本历史里，但当前生效的是最新一次
        series = world.north.get("north-biweekly")
        same_rid = [ov for ov in series.overrides
                    if ov.recurrence_id == original]
        self.assertEqual(len(same_rid), 2)
        effective = series.override_for(original)
        self.assertEqual(effective.new_start, second)

    def test_accepted_room_transfer_appears_in_target_room(self):
        world = build_world()
        target = local(2026, 11, 5, 16, 0)
        receipt = world.engine.reschedule_instance(
            "north-biweekly", local(2026, 11, 18, 10, 0), target, "接待室A")
        self.assertEqual(receipt.action, "RESCHEDULE")
        ics = world.lender.export()
        roots = ICalendarReader().parse(ics)
        rooms = []
        for comp in ICalendarReader()._all_components(roots):
            if comp["_name"] != "VEVENT":
                continue
            props = {k: v for k, _, v in comp["_props"]}
            if props.get("DTSTART") == "20261105T210000Z":
                rooms.append(props["LOCATION"])
        self.assertEqual(rooms, ["接待室A"])

    def test_override_room_survives_internal_ical_roundtrip(self):
        world = build_world()
        world.engine.reschedule_instance(
            "north-biweekly", local(2026, 11, 18, 10, 0),
            local(2026, 11, 5, 16, 0), "接待室A",
            moment=local(2026, 11, 1, 9, 0))
        ics = ICalendarWriter(dtstamp=FIXED_DTSTAMP).write_internal(
            world.north.series)
        self.assertIn(
            "RECURRENCE-ID;TZID=America/New_York:20261118T100000", ics)
        self.assertIn("LOCATION:接待室A", ics)
        restored = ICalendarReader().load_series(
            ics, world.rooms, owner="desk-north")
        ov = next(ov for ov in restored[0].overrides if ov.is_reschedule)
        self.assertEqual(ov.room_name, "接待室A")
        # 还原后的档案汇总占用应归到目标房间
        from caldesk.model import InternalArchive
        archive = InternalArchive(firm="北馆")
        archive.add_series(restored[0])
        rooms_at = [r.name for r, s, e, _x, _ov in archive.all_occupancy()
                    if s.strftime("%Y%m%dT%H%M") == "20261105T1600"]
        self.assertEqual(rooms_at, ["接待室A"])


class CredentialChainTests(unittest.TestCase):
    def setUp(self):
        self.auth = make_authority(feed=PublicBulletinFeed(2))
        self.t0 = local(2026, 11, 1, 9, 0)
        self.s1 = slot("合成房位甲", 11, 10, 10, 0, sid="S1")
        self.s2 = slot("合成房位乙", 11, 5, 16, 0, sid="S2")

    def test_token_roundtrip_and_independent_verification(self):
        v1 = self.auth.publish([self.s1], issued_at=self.t0)
        token = v1.to_token()
        parsed = BulletinCredential.parse_token(token)
        self.assertEqual(parsed.version, 1)
        self.assertTrue(parsed.verify_signature(SECRET))
        self.assertTrue(parsed.verify_chain_binding())
        # 接收端只用自己持有的信任密钥即可独立核验，不接触发版对象
        node = make_node()
        rec = node.try_receive(token, self.t0)
        self.assertTrue(rec.accepted)
        self.assertEqual(node.current().slots[0].room, "合成房位甲")

    def test_each_release_binds_actual_window_and_continuous_chain(self):
        v1 = self.auth.publish([self.s1], issued_at=local(2026, 11, 1, 9, 0),
                               authority_until=local(2026, 11, 2, 12, 0))
        v2 = self.auth.publish([self.s1, self.s2],
                               issued_at=local(2026, 11, 1, 9, 10))
        self.assertEqual(v2.prev_digest, v1.chain_digest)
        # 覆盖窗绑定包内最早起点与最晚终点
        self.assertEqual(v2.coverage_start, as_utc(self.s2.start))
        self.assertEqual(v2.coverage_end, as_utc(self.s1.end))
        node = make_node()
        node.receive(v1)
        node.receive(v2)
        self.assertEqual([c.version for c in node.history()], [1, 2])
        # 公开窗口只留近两版
        self.assertEqual([c.version for c in self.auth.feed.latest()], [1, 2])
        v3 = self.auth.publish([self.s2], issued_at=local(2026, 11, 1, 9, 20))
        self.assertEqual([c.version for c in self.auth.feed.latest()], [2, 3])

    def test_tampered_token_is_bad_signature_and_state_unchanged(self):
        v1 = self.auth.publish([self.s1], issued_at=self.t0)
        node = make_node()
        node.receive(v1)
        bad = v1.to_token().replace("2026-11-10T15:00:00Z",
                                   "2026-11-11T15:00:00Z")
        before = node.effective_version
        with self.assertRaises(BulletinRejected) as cm:
            node.receive_token(bad)
        self.assertEqual(cm.exception.code, BAD_SIGNATURE)
        self.assertEqual(node.effective_version, before)

    def test_gap_and_broken_link_rejected(self):
        v1 = self.auth.publish([self.s1], issued_at=self.t0)
        v2 = self.auth.publish([self.s1], issued_at=local(2026, 11, 1, 10, 0))
        fresh = make_node()
        with self.assertRaises(BulletinRejected) as cm:
            fresh.receive(v2)  # 空链直接收 v2
        self.assertEqual(cm.exception.code, CHAIN_BROKEN)
        self.assertEqual(fresh.effective_version, 0)
        # 按序接收则通过
        fresh.receive(v1)
        fresh.receive(v2)
        self.assertEqual(fresh.effective_version, 2)

    def test_retired_version_rejected_even_if_signature_valid(self):
        v1 = self.auth.publish([self.s1], issued_at=self.t0)
        v2 = self.auth.publish([self.s1, self.s2],
                               issued_at=local(2026, 11, 1, 9, 10))
        v3 = self.auth.publish([self.s2], issued_at=local(2026, 11, 1, 9, 20),
                               retire=[1])
        baseline = make_node()
        baseline.adopt_baseline(v3, until=local(2026, 11, 2, 12, 0))
        # v1 在发布方明确退役清单中 → VERSION_RETIRED
        with self.assertRaises(BulletinRejected) as cm:
            baseline.receive(v1)
        self.assertEqual(cm.exception.code, VERSION_RETIRED)
        # v2 未被点名退役，但低于基准高水位 → VERSION_ROLLBACK
        with self.assertRaises(BulletinRejected) as cm2:
            baseline.receive(v2)
        self.assertEqual(cm2.exception.code, VERSION_ROLLBACK)
        self.assertEqual(baseline.effective_version, 3)

    def test_identical_redelivery_is_idempotent_conflict_differs(self):
        v1 = self.auth.publish([self.s1], issued_at=self.t0)
        node = make_node()
        self.assertEqual(node.try_receive(v1.to_token()).code, None)
        again = node.try_receive(v1.to_token())
        self.assertTrue(again.accepted)
        self.assertEqual(again.code, "DUPLICATE_VERSION")
        # 同版本号、不同内容（同密钥另一发版实例）→ 冲突
        other = make_authority()
        c_other = other.publish([slot("合成房位甲", 11, 11, 10, 0)],
                                issued_at=self.t0)
        with self.assertRaises(BulletinRejected) as cm:
            node.receive(c_other)
        self.assertEqual(cm.exception.code, VERSION_CONFLICT)


class TrustAndSuccessionTests(unittest.TestCase):
    def _succession_setup(self, revoke=False):
        cal = CAL
        old_secret, new_secret = b"old-secret", b"new-secret"
        old_auth = BulletinAuthority(cal, "pub-old", "k-old", old_secret)
        cred_old = old_auth.publish([slot("房丙", 11, 20, 10, 0)],
                                    issued_at=local(2026, 11, 3, 9, 0))
        delegation = old_auth.delegate_succession(
            "pub-new", "k-new", [cal], issued_at=local(2026, 11, 3, 9, 1))
        new_auth = BulletinAuthority(cal, "pub-new", "k-new", new_secret)
        cred_new = new_auth.publish([slot("房丙", 11, 20, 10, 0)],
                                    issued_at=local(2026, 11, 3, 9, 2))
        trust = (TrustStore()
                 .register_key("pub-old", "k-old", old_secret)
                 .register_key("pub-new", "k-new", new_secret)
                 .add_anchor("pub-old", cal))
        trust.accept_delegation(delegation, moment=local(2026, 11, 3, 9, 2))
        if revoke:
            trust.revoke_succession("pub-new")
        return trust, cred_old, cred_new, delegation, new_secret

    def test_successor_package_accepted_via_delegation(self):
        trust, _old, cred_new, _d, new_secret = self._succession_setup()
        node = SyncNode(trust, DutyRoster(), calendar_id=CAL)
        rec = node.try_receive(cred_new.to_token(), local(2026, 11, 3, 9, 3))
        self.assertTrue(rec.accepted, rec.detail)
        self.assertEqual(node.effective_version, 1)
        # 令牌签名本身在撤销前后都仍可密码学核验
        self.assertTrue(
            BulletinCredential.parse_token(cred_new.to_token())
            .verify_signature(new_secret))

    def test_revoking_succession_rejects_the_same_fixed_package(self):
        trust, cred_old, cred_new, _d, _sec = self._succession_setup(revoke=True)
        token = cred_new.to_token()  # 固定同一有效包
        node = SyncNode(trust, DutyRoster(), calendar_id=CAL)
        with self.assertRaises(BulletinRejected) as cm:
            node.receive_token(token, local(2026, 11, 3, 9, 4))
        self.assertEqual(cm.exception.code, SUCCESSOR_REVOKED)
        self.assertEqual(node.effective_version, 0)
        # 原锚点发布者的包不受影响
        old_node = SyncNode(trust, DutyRoster(), calendar_id=CAL)
        old_node.receive(cred_old)
        self.assertEqual(old_node.effective_version, 1)

    def test_delegation_token_is_independently_verifiable_and_tamper_checked(self):
        import json
        _t, _o, _n, delegation, _new_secret = self._succession_setup()
        old_secret = b"old-secret"
        reparsed = TrustDelegation.parse_token(delegation.to_token())
        self.assertTrue(reparsed.verify(old_secret))
        env = json.loads(delegation.to_token())
        env["calendar_ids"] = [CAL, "intruder-cal"]
        forged = TrustDelegation.parse_token(json.dumps(env))
        self.assertFalse(forged.verify(old_secret))
        store = TrustStore().register_key("pub-old", "k-old", old_secret)
        store.add_anchor("pub-old", CAL)  # 锚点范围不含 intruder-cal
        with self.assertRaises(BulletinRejected) as cm:
            store.accept_delegation(forged, moment=local(2026, 11, 3, 9, 2))
        # 篡改后签名先验不过；若重签则范围超出锚点会被 SCOPE 拦截
        self.assertIn(cm.exception.code, (BAD_SIGNATURE, SCOPE_NOT_TRUSTED))

    def test_unknown_untrusted_scope_and_revoked_anchor(self):
        auth = make_authority()
        cred = auth.publish([self_slot()], issued_at=local(2026, 11, 1, 9, 0))
        # 未知发布人（密钥未登记）
        ghost = BulletinAuthority(CAL, "ghost", "k", b"x").publish(
            [self_slot()], issued_at=local(2026, 11, 1, 9, 0))
        with self.assertRaises(BulletinRejected) as cm:
            make_node(TrustStore()).receive(ghost)
        self.assertEqual(cm.exception.code, UNKNOWN_PUBLISHER)
        # 有密钥但无信任
        t = TrustStore().register_key("pub", "k1", SECRET)
        with self.assertRaises(BulletinRejected) as cm2:
            make_node(t).receive(cred)
        self.assertEqual(cm2.exception.code, PUBLISHER_NOT_TRUSTED)
        # 信任范围是别的公报
        t3 = make_trust("other-cal")
        with self.assertRaises(BulletinRejected) as cm3:
            make_node(t3).receive(cred)
        self.assertEqual(cm3.exception.code, SCOPE_NOT_TRUSTED)
        # 直接撤销发布人
        t4 = make_trust(CAL)
        t4.revoke_publisher("pub")
        with self.assertRaises(BulletinRejected) as cm4:
            make_node(t4).receive(cred)
        self.assertEqual(cm4.exception.code, PUBLISHER_REVOKED)


def self_slot():
    return slot("合成房位甲", 11, 10, 10, 0)


class DutyAndCommitmentTests(unittest.TestCase):
    def setUp(self):
        self.auth = make_authority()
        self.slot_now = slot("合成房位甲", 11, 12, 14, 0, sid="NEW")
        self.old_slot = slot("合成房位乙", 11, 4, 16, 0, sid="MOVE1")
        self.v1 = self.auth.publish(
            [slot("合成房位甲", 11, 10, 10, 0), self.old_slot],
            issued_at=local(2026, 11, 1, 9, 0))
        self.v3 = self.auth.publish(
            [slot("合成房位甲", 11, 10, 10, 0),
             slot("合成房位乙", 11, 5, 16, 0), self.slot_now],
            issued_at=local(2026, 11, 1, 9, 20))
        self.roster = DutyRoster([DutyGrant(
            "duty-nan", CAL, local(2026, 11, 1, 0, 0),
            local(2026, 11, 30, 23, 59),
            frozenset({"合成房位甲", "合成房位乙"}))])
        self.node = make_node(make_trust(CAL), self.roster)
        self.node.receive(self.v1)
        self.node.receive(self.v3)

    def test_legal_order_lands_on_current_version_with_authority(self):
        c = self.node.open_commitment(
            customer_ref="顾客B（本地）", slot=self.slot_now,
            officer_id="duty-nan", moment=local(2026, 11, 2, 10, 30))
        self.assertEqual(c.based_on_version, self.v3.version)
        self.assertEqual(c.status, "CONFIRMED")
        self.assertEqual(c.source_chain_digest, self.v3.chain_digest)
        self.assertEqual(len(self.node.commitments), 1)

    def test_duty_authority_required(self):
        with self.assertRaises(BulletinRejected) as cm:
            self.node.open_commitment(
                customer_ref="x", slot=self.slot_now,
                officer_id="duty-out", moment=local(2026, 11, 2, 10, 30))
        self.assertEqual(cm.exception.code, DUTY_NOT_AUTHORIZED)
        # 超出班次时间
        night_roster = DutyRoster([DutyGrant(
            "duty-nan", CAL, local(2026, 11, 2, 8, 0),
            local(2026, 11, 2, 12, 0), frozenset({"合成房位甲"}))])
        night_node = make_node(make_trust(CAL), night_roster)
        night_node.receive(self.v1)
        night_node.receive(self.v3)
        with self.assertRaises(BulletinRejected) as cm2:
            night_node.open_commitment(
                customer_ref="x", slot=self.slot_now,
                officer_id="duty-nan", moment=local(2026, 11, 2, 13, 0))
        self.assertEqual(cm2.exception.code, DUTY_NOT_AUTHORIZED)
        # 房位不在授权范围
        room_roster = DutyRoster([DutyGrant(
            "duty-nan", CAL, local(2026, 11, 1, 0, 0),
            local(2026, 11, 30, 23, 59), frozenset({"合成房位甲"}))])
        room_node = make_node(make_trust(CAL), room_roster)
        room_node.receive(self.v1)
        room_node.receive(self.v3)
        with self.assertRaises(BulletinRejected) as cm3:
            room_node.open_commitment(
                customer_ref="x",
                slot=slot("合成房位乙", 11, 5, 16, 0),
                officer_id="duty-nan", moment=local(2026, 11, 2, 10, 0))
        self.assertEqual(cm3.exception.code, DUTY_NOT_AUTHORIZED)

    def test_stale_bulletin_slot_cannot_ground_new_commitment(self):
        with self.assertRaises(BulletinRejected) as cm:
            self.node.open_commitment(
                customer_ref="顾客C", slot=self.old_slot,
                officer_id="duty-nan", moment=local(2026, 11, 2, 10, 31))
        self.assertEqual(cm.exception.code, SLOT_NOT_IN_BULLETIN)
        # 旧时段曾在 v1 出现——历史可查，但不能作新承诺依据
        self.assertEqual(self.node._find_slot_in_history(CAL, self.old_slot), 1)

    def test_duplicate_slot_rejected(self):
        self.node.open_commitment(customer_ref="顾客1", slot=self.slot_now,
                                  officer_id="duty-nan",
                                  moment=local(2026, 11, 2, 10, 0))
        with self.assertRaises(BulletinRejected) as cm:
            self.node.open_commitment(customer_ref="顾客2", slot=self.slot_now,
                                      officer_id="duty-nan",
                                      moment=local(2026, 11, 2, 10, 1))
        self.assertEqual(cm.exception.code, SLOT_ALREADY_COMMITTED)

    def test_credential_authority_window_expiry(self):
        auth = make_authority()
        cred = auth.publish([self.slot_now], issued_at=local(2026, 11, 1, 9, 0),
                            authority_until=local(2026, 11, 2, 12, 0))
        node = make_node(make_trust(CAL), self.roster)
        node.receive(cred)
        with self.assertRaises(BulletinRejected) as cm:
            node.open_commitment(customer_ref="x", slot=self.slot_now,
                                 officer_id="duty-nan",
                                 moment=local(2026, 11, 2, 12, 1))
        self.assertEqual(cm.exception.code, CREDENTIAL_AUTHORITY_EXPIRED)

    def test_offline_baseline_deadline_then_reconnect_advances(self):
        auth = make_authority()
        base_slot = slot("合成房位甲", 11, 10, 10, 0)
        base = auth.publish(
            [base_slot], issued_at=local(2026, 11, 1, 15, 10),
            authority_until=local(2026, 11, 2, 13, 0))
        node = make_node(make_trust(CAL), DutyRoster([DutyGrant(
            "duty-nan", CAL, local(2026, 11, 1, 0, 0),
            local(2026, 11, 30, 23, 59),
            frozenset({"合成房位甲", "合成房位乙", "合成房位丙"}))]))
        node.adopt_baseline(base, until=local(2026, 11, 2, 12, 0),
                            moment=local(2026, 11, 2, 7, 55))
        # 期限内可离线接单
        c = node.open_commitment(customer_ref="离线顾客", slot=base_slot,
                                 officer_id="duty-nan",
                                 moment=local(2026, 11, 2, 11, 0))
        self.assertEqual(c.status, "CONFIRMED")
        # 过了基准期限 → 拦截（即使时段仍在现行包、值班权限仍有效）
        with self.assertRaises(BulletinRejected) as cm:
            node.open_commitment(customer_ref="离线顾客2", slot=base_slot,
                                 officer_id="duty-nan",
                                 moment=local(2026, 11, 2, 12, 5))
        self.assertEqual(cm.exception.code, OFFLINE_BASELINE_EXPIRED)
        # 回联网并拿到新版后清除离线期限，单向推进
        new_slot = slot("合成房位丙", 11, 13, 9, 0)
        v2 = auth.publish([base_slot, new_slot],
                          issued_at=local(2026, 11, 2, 13, 40),
                          authority_until=local(2026, 11, 3, 18, 0))
        node.reconnect(local(2026, 11, 2, 14, 0))
        node.receive(v2)
        c2 = node.open_commitment(customer_ref="联网顾客", slot=new_slot,
                                  officer_id="duty-nan",
                                  moment=local(2026, 11, 2, 14, 5))
        self.assertEqual(c2.based_on_version, 2)
        self.assertEqual(node.effective_version, 2)

    def test_old_version_commitment_stays_redeemable(self):
        old = LocalCommitment(
            "C-OLD-1", CAL, based_on_version=1,
            source_chain_digest="deadbeef", slot=self.v1.slots[0],
            customer_ref="顾客A", officer_id="duty-lin",
            created_at=local(2026, 11, 1, 10, 0))
        self.node.commitments.append(old)
        redeemed = self.node.redeem_commitment("C-OLD-1",
                                               local(2026, 11, 2, 11, 30))
        self.assertEqual(redeemed.status, "REDEEMED")
        self.assertIsNotNone(redeemed.redeemed_at)
        with self.assertRaises(BulletinRejected) as cm:
            self.node.redeem_commitment("C-OLD-1",
                                        local(2026, 11, 2, 12, 0))
        self.assertEqual(cm.exception.code, COMMITMENT_ALREADY_REDEEMED)
        with self.assertRaises(BulletinRejected) as cm2:
            self.node.redeem_commitment("NO-SUCH", local(2026, 11, 2, 12, 0))
        self.assertEqual(cm2.exception.code,
                         "COMMITMENT_NOT_FOUND")
        # 台账始终可查
        self.assertEqual(len(self.node.commitments_for_customer("顾客A")), 1)


class OfflineWalkthroughTests(unittest.TestCase):
    """整段题面走查（caldesk.bulletin_demo）的最终状态与拒绝类别。"""

    @classmethod
    def setUpClass(cls):
        cls.report = run_bulletin_demo()

    def test_act1_corrected_chain_and_first_order(self):
        act = next(a for a in self.report.acts if a["name"] == "改期版本链与首笔接单")
        self.assertEqual(act["effective_version"], 3)
        self.assertEqual(act["chain_history"], [1, 2, 3])
        self.assertTrue(act["corrected_time_published"])
        self.assertFalse(act["first_time_still_published"])
        self.assertTrue(act["first_commitment"].startswith("C-"))

    def test_act2_offline_path_final_state(self):
        act = next(a for a in self.report.acts
                   if a["name"] == "离线班次路线一")
        self.assertIn("路线一", act["chosen_path"])
        self.assertEqual(act["publisher_chain"], [1, 2, 3, 4, 5])
        self.assertEqual(act["node_history_versions"], [3, 4, 5])
        self.assertEqual(act["effective_version"], 5)
        self.assertEqual(act["feed_window_at_shift"], [3, 4])
        self.assertEqual(act["feed_window_after_reconnect"], [4, 5])
        self.assertTrue(act["old_commitment_redeemable"])
        statuses = {c["id"]: c["status"] for c in act["commitments"]}
        self.assertEqual(statuses["C-OLD-1"], "REDEEMED")
        self.assertEqual(statuses["C-offline-shift-bulletin-0001"], "CONFIRMED")
        self.assertEqual(statuses["C-offline-shift-bulletin-0002"], "CONFIRMED")

    def test_act3_succession_revocation_category(self):
        act = next(a for a in self.report.acts
                   if a["name"] == "接班信任撤销")
        self.assertTrue(act["fixed_token_signature_still_valid"])
        self.assertTrue(act["delegation_token_independently_verifiable"])
        self.assertEqual(act["accepted_before_revocation_version"], 1)
        self.assertEqual(act["rejected_after_revocation_code"], SUCCESSOR_REVOKED)
        self.assertEqual(act["revoked_node_effective_version"], 0)
        self.assertEqual(act["old_anchor_still_accepted_version"], 1)

    def test_all_required_rejection_categories_observed(self):
        codes = set(self.report.rejection_codes)
        for required in (BAD_SIGNATURE, UNKNOWN_PUBLISHER,
                         PUBLISHER_NOT_TRUSTED, SUCCESSOR_REVOKED,
                         SCOPE_NOT_TRUSTED, VERSION_ROLLBACK, VERSION_RETIRED,
                         VERSION_CONFLICT, CHAIN_BROKEN,
                         CREDENTIAL_AUTHORITY_EXPIRED, OFFLINE_BASELINE_EXPIRED,
                         DUTY_NOT_AUTHORIZED, SLOT_NOT_IN_BULLETIN,
                         SLOT_ALREADY_COMMITTED, COMMITMENT_ALREADY_REDEEMED):
            self.assertIn(required, codes, f"未触发拒绝类别 {required}")


if __name__ == "__main__":
    unittest.main()
