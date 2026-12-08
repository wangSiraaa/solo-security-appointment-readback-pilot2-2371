"""可移隔断信任分区、短时显示租约与独立投屏隔离控制的测试。

每条题面要求都有可执行断言；变异验证通过 ``run_verification`` 把真实
产物（JSON/SVG/HTML/MD）写到临时目录后再读回核对——即“从真实输出
看到分区决定”。
"""

import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import timedelta
from pathlib import Path

from caldesk.graphics import render_panel_svg
from caldesk.simulate import T, build_bundle, run_main, run_revert, run_verification
from caldesk.partition import (
    BLOCK_CROSS_ZONE, BLOCK_GRANT_SCOPE, BLOCK_GRANT_EXPIRED,
    BLOCK_NO_PRIVATE_ZONE, BLOCK_NO_ROLE, BLOCK_PARTITION_UNCONFIRMED,
    BLOCK_PRIVATE_TO_SHARED, BLOCK_SCOPE_SUPERSEDED, BLOCK_STALE_GENERATION, PRIVATE, PUBLIC,
    CastRequest, PartitionReport, RoomScopeEvidence, RoomScopeRegistry,
    SCREEN_NORTH, SCREEN_SOUTH, SCREEN_SHARED, Topology,
    REPORT_FULLY_RETRACTED, REPORT_MOVING, REPORT_ZONE_IN_PLACE,
    ZONE_NORTH, ZONE_SOUTH,
)


def req(request_id, at, screen, caster, material, **kw):
    return CastRequest(request_id=request_id, at=at, screen_id=screen,
                       caster_id=caster, material_id=material, **kw)


class PartitionEnforcementTests(unittest.TestCase):
    def test_joined_state_blocks_private_everywhere_and_shared_hard_rule(self):
        b = build_bundle("joined")
        c = b.controller
        # 私密内容→共用屏：与角色无关的最高硬禁
        d = c.route(req("r-shared", T(9, 0), SCREEN_SHARED, "caster-n",
                        "PRIV-N-01"))
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason_code, BLOCK_PRIVATE_TO_SHARED)
        self.assertEqual(c.frames[SCREEN_SHARED].mode, "IDLE")  # 被拒不改输出
        # JOINED 下北室私密屏也没有可信私密分区
        d2 = c.route(req("r-n", T(9, 0, 1), SCREEN_NORTH, "caster-n",
                        "PRIV-N-01"))
        self.assertEqual(d2.reason_code, BLOCK_NO_PRIVATE_ZONE)

    def test_moving_report_makes_position_unknown_and_denies_lease(self):
        b = build_bundle("joined")
        b.site.apply_report(PartitionReport("R-MV", T(9, 2), REPORT_MOVING))
        ld = b.authority.issue(
            T(9, 2, 1), zone_id=ZONE_NORTH, screen_id=SCREEN_NORTH,
            content_class=PRIVATE, caster_id="caster-n",
            program_id="PROG-N", scope_uid="north-biweekly")
        self.assertFalse(ld.ok)
        self.assertEqual(ld.reason_code, BLOCK_PARTITION_UNCONFIRMED)
        d = b.controller.route(
            req("r", T(9, 2, 2), SCREEN_NORTH, "caster-n", "PRIV-N-01"))
        self.assertEqual(d.reason_code, BLOCK_PARTITION_UNCONFIRMED)

    def test_partial_confirmed_side_gets_short_lease_and_renews(self):
        b = build_bundle("joined")
        b.site.apply_report(PartitionReport(
            "R-N", T(9, 3), REPORT_ZONE_IN_PLACE, zone=ZONE_NORTH))
        zd = b.site.decide(T(9, 3))
        self.assertEqual(zd.topology, Topology.PARTIAL)
        self.assertIn(ZONE_NORTH, zd.trusted_private_zones)
        self.assertNotIn(ZONE_SOUTH, zd.trusted_private_zones)
        self.assertEqual(zd.zone_generations[ZONE_NORTH], 1)

        ld = b.authority.issue(
            T(9, 3, 10), zone_id=ZONE_NORTH, screen_id=SCREEN_NORTH,
            content_class=PRIVATE, caster_id="caster-n",
            program_id="PROG-N-01", scope_uid="north-biweekly")
        self.assertTrue(ld.ok, ld.detail)
        self.assertEqual(ld.lease.ttl_seconds, 120)
        self.assertEqual(ld.lease.scope_receipt_id, b.receipt_n.receipt_id)

        d = b.controller.route(req(
            "live", T(9, 3, 20), SCREEN_NORTH, "caster-n", "PRIV-N-01",
            lease_id=ld.lease.lease_id, client_zone_generation=1))
        self.assertTrue(d.allowed, d.reason)
        self.assertEqual(b.controller.frames[SCREEN_NORTH].mode, PRIVATE)

        # 另一侧反馈迟来：不签租约
        ld_s = b.authority.issue(
            T(9, 4), zone_id=ZONE_SOUTH, screen_id=SCREEN_SOUTH,
            content_class=PRIVATE, caster_id="caster-s",
            program_id="PROG-S-01", scope_uid="south-partition")
        self.assertFalse(ld_s.ok)
        self.assertEqual(ld_s.reason_code, BLOCK_PARTITION_UNCONFIRMED)

        # 到期前续期：节目承诺连续，有效期顺延 120 秒
        rn = b.authority.renew(ld.lease.lease_id, T(9, 4, 0))
        self.assertTrue(rn.ok, rn.detail)
        self.assertEqual(rn.lease.renewals, 1)
        self.assertEqual(rn.lease.expires_at, T(9, 6, 0))

    def test_lease_expiry_is_enforced(self):
        b = build_bundle("joined", lease_ttl=timedelta(seconds=60))
        b.site.apply_report(PartitionReport(
            "R-N", T(9, 3), REPORT_ZONE_IN_PLACE, zone=ZONE_NORTH))
        ld = b.authority.issue(
            T(9, 3, 10), zone_id=ZONE_NORTH, screen_id=SCREEN_NORTH,
            content_class=PRIVATE, caster_id="caster-n", program_id="P",
            scope_uid="north-biweekly")
        lease_id = ld.lease.lease_id
        # 自然过期后请求
        d = b.controller.route(req(
            "expired", T(9, 4, 20), SCREEN_NORTH, "caster-n", "PRIV-N-01",
            lease_id=lease_id))
        self.assertEqual(d.reason_code, "BLOCK_LEASE_EXPIRED")
        self.assertEqual(b.authority.leases[lease_id].status, "EXPIRED")
        # 过期租约不能续
        rn = b.authority.renew(lease_id, T(9, 4, 30))
        self.assertFalse(rn.ok)

    def test_cross_zone_and_role_scope_blocks(self):
        b = build_bundle("divided")
        # 南室角色投北室素材到南室屏 → 跨区
        d = b.controller.route(req(
            "cross", T(9, 1), SCREEN_SOUTH, "caster-s", "PRIV-N-01"))
        self.assertEqual(d.reason_code, BLOCK_CROSS_ZONE)
        # 北室角色投南室屏 → 门侧/发布范围不符
        d2 = b.controller.route(req(
            "scope", T(9, 1, 1), SCREEN_SOUTH, "caster-n", "PRIV-N-01"))
        self.assertEqual(d2.reason_code, BLOCK_GRANT_SCOPE)
        # 北室角色投共用屏 → 私密硬禁（优先于角色范围）
        d3 = b.controller.route(req(
            "shared", T(9, 1, 2), SCREEN_SHARED, "caster-n", "PRIV-N-01"))
        self.assertEqual(d3.reason_code, BLOCK_PRIVATE_TO_SHARED)

    def test_revert_marks_lease_stale_and_blocks_old_generation_request(self):
        b = build_bundle("divided", lease_ttl=timedelta(seconds=300))
        ld = b.authority.issue(
            T(9, 1), zone_id=ZONE_NORTH, screen_id=SCREEN_NORTH,
            content_class=PRIVATE, caster_id="caster-n", program_id="P",
            scope_uid="north-biweekly")
        lease = ld.lease
        d = b.controller.route(req(
            "live", T(9, 1, 10), SCREEN_NORTH, "caster-n", "PRIV-N-01",
            lease_id=lease.lease_id, client_zone_generation=1, client_epoch=1))
        self.assertTrue(d.allowed)

        b.site.apply_report(PartitionReport("MV", T(9, 2), REPORT_MOVING))
        sw = b.controller.reconcile(T(9, 2), "revert-moving")
        self.assertTrue(any(s.screen_id == SCREEN_NORTH for s in sw))

        b.site.apply_report(PartitionReport(
            "JOIN", T(9, 4), REPORT_FULLY_RETRACTED))
        b.controller.reconcile(T(9, 4), "revert-joined")
        self.assertEqual(b.controller.frames[SCREEN_NORTH].mode, "SAFE")
        self.assertEqual(lease.status, "STALE")
        self.assertEqual(b.site.zone_generation[ZONE_NORTH], 2)

        # 改回后的陈旧请求（旧切屏采样世代）
        d2 = b.controller.route(req(
            "stale", T(9, 4, 30), SCREEN_NORTH, "caster-n", "PRIV-N-01",
            lease_id=lease.lease_id, client_zone_generation=1,
            client_epoch=1, channel="auto-retry"))
        self.assertFalse(d2.allowed)
        self.assertEqual(d2.reason_code, BLOCK_STALE_GENERATION)

        # 公共底座在改回后仍可用
        dp = b.controller.route(req(
            "pub", T(9, 5), SCREEN_SHARED, "caster-pub", "PUB-DEMO-01"))
        self.assertTrue(dp.allowed)
        self.assertIn("PUB-DEMO-01", b.controller.public_materials_broadcast())

    def test_revoking_caster_without_touching_zones_withdraws_private(self):
        b = build_bundle("divided")
        ld = b.authority.issue(
            T(9, 1), zone_id=ZONE_NORTH, screen_id=SCREEN_NORTH,
            content_class=PRIVATE, caster_id="caster-n", program_id="P",
            scope_uid="north-biweekly")
        self.assertTrue(b.controller.route(req(
            "live", T(9, 1, 10), SCREEN_NORTH, "caster-n", "PRIV-N-01",
            lease_id=ld.lease.lease_id)).allowed)
        grant = b.authz.revoke_caster("caster-n", T(9, 2), "演练撤权")
        self.assertFalse(grant.active)
        sw = b.controller.reconcile(T(9, 2), "caster-revoked")
        self.assertEqual(sw[0].reason_code, BLOCK_NO_ROLE)
        self.assertEqual(b.controller.frames[SCREEN_NORTH].mode, "SAFE")
        d = b.controller.route(req(
            "after-revoke", T(9, 2, 10), SCREEN_NORTH, "caster-n",
            "PRIV-N-01", lease_id=ld.lease.lease_id))
        self.assertEqual(d.reason_code, BLOCK_NO_ROLE)
        # 可信分区本身没有被改动
        self.assertEqual(b.site.decide(T(9, 2, 11)).topology, Topology.DIVIDED)

    def test_grant_natural_expiry_ends_authorization_and_withdraws(self):
        b = build_bundle("divided")
        grant = b.authz.for_caster("caster-n")
        grant.expires_at = T(9, 0)  # 较早授权在 09:00 自然到期
        ld = b.authority.issue(
            T(8, 59), zone_id=ZONE_NORTH, screen_id=SCREEN_NORTH,
            content_class=PRIVATE, caster_id="caster-n", program_id="P",
            scope_uid="north-biweekly")
        self.assertTrue(ld.ok)
        self.assertTrue(b.controller.route(req(
            "live-before-expiry", T(8, 59, 30), SCREEN_NORTH, "caster-n",
            "PRIV-N-01", lease_id=ld.lease.lease_id)).allowed)
        # 到期后的新请求得到专用到期码（区别于主动撤权 NO_ROLE）
        d = b.controller.route(req(
            "after-expiry", T(9, 1), SCREEN_NORTH, "caster-n", "PRIV-N-01"))
        self.assertEqual(d.reason_code, BLOCK_GRANT_EXPIRED)
        # 对账时仍在播的私密画面被切安全输出
        switches = b.controller.reconcile(T(9, 1, 5), "grant-expired")
        self.assertTrue(any(s.screen_id == SCREEN_NORTH
                            and s.reason_code == BLOCK_GRANT_EXPIRED
                            for s in switches))
        self.assertEqual(b.controller.frames[SCREEN_NORTH].mode, "SAFE")

    def test_superseded_room_scope_blocks_lease_consumption(self):
        b = build_bundle("divided")
        ld = b.authority.issue(
            T(9, 1), zone_id=ZONE_NORTH, screen_id=SCREEN_NORTH,
            content_class=PRIVATE, caster_id="caster-n", program_id="P",
            scope_uid="north-biweekly")
        self.assertEqual(ld.lease.scope_receipt_id, b.receipt_n.receipt_id)
        # 出现更新的合法换屋回单 → 旧范围证据缩窄/取代
        b.authority.scopes = RoomScopeRegistry([
            RoomScopeEvidence("north-biweekly", "R-NEW-999", "接待室A", T(9, 0))])
        d = b.controller.route(req(
            "scope-old", T(9, 1, 10), SCREEN_NORTH, "caster-n", "PRIV-N-01",
            lease_id=ld.lease.lease_id))
        self.assertEqual(d.reason_code, BLOCK_SCOPE_SUPERSEDED)


class ScenarioAndVerificationTests(unittest.TestCase):
    def test_main_keeps_one_authorized_private_and_one_public_demo(self):
        m = run_main("baseline")
        self.assertEqual(m["invariant_errors"], [])
        codes = [d["reason_code"] for d in m["trace"]["decisions"]]
        for code in (BLOCK_PRIVATE_TO_SHARED, BLOCK_CROSS_ZONE,
                     BLOCK_PARTITION_UNCONFIRMED, "OK"):
            self.assertIn(code, codes)

        private_allow = [d for d in m["trace"]["decisions"]
                        if d["allowed"] and d["classification"] == PRIVATE]
        public_allow = [d for d in m["trace"]["decisions"]
                        if d["allowed"] and d["classification"] == PUBLIC]
        self.assertGreaterEqual(len(private_allow), 2)
        self.assertTrue(any(d["screen_id"] == SCREEN_SHARED
                            for d in public_allow))
        # 终态：北室私密显示仍在（承诺的节目），共用屏是公共演示
        self.assertEqual(m["trace"]["frames"][SCREEN_NORTH]["mode"], PRIVATE)
        self.assertEqual(m["trace"]["frames"][SCREEN_SHARED]["mode"], PUBLIC)
        # 公共台账只含公共资料且保留了那条演示
        self.assertTrue(m["trace"]["public_ledger"])
        self.assertTrue(all(e["material_id"] == "PUB-DEMO-01"
                            for e in m["trace"]["public_ledger"]))
        # 北室节目承诺未被释放
        commitments = {c["commitment_id"]: c
                       for c in m["trace"]["commitments"]}
        self.assertEqual(commitments["COMMIT-N-1"]["status"], "ACTIVE")
        # 换屋证据审计一致，两个房间分别是 A/B
        self.assertTrue(m["evidence_audit"]["consistent"])
        rooms = {r["new_room"] for r in m["legal_receipts"]}
        self.assertEqual(rooms, {"接待室A", "接待室B"})

    def test_report_only_mutation_changes_zone_decision_in_trace(self):
        base = run_main("baseline")
        mut = run_main("report_unconfirmed")
        rev = run_main("revoke_north")
        revert = run_revert()

        def final_zone(run):
            return next(s for s in run["steps"]
                        if s["key"] == "invariant_check")["zone"]["topology"]

        self.assertEqual(final_zone(base), Topology.DIVIDED.value)
        # M1：唯一改动是南室实际隔断回报 → 真实输出的分区决定变为 UNKNOWN
        self.assertEqual(final_zone(mut), Topology.UNKNOWN.value)
        self.assertTrue(any(s["key"] == "south_private_live"
                            for s in base["steps"]))
        self.assertFalse(any(s["key"] == "south_private_live"
                             for s in mut["steps"]))
        # M2：分区回报完全不变，仅撤投屏人授权 → 分区决定仍是 DIVIDED
        self.assertEqual(final_zone(rev), Topology.DIVIDED.value)
        nf = next(s for s in rev["steps"]
                  if s["key"] == "north_final_switch")["decisions"][-1]
        self.assertFalse(nf["allowed"])
        self.assertEqual(nf["reason_code"], BLOCK_NO_ROLE)
        # 被拒判定里照样能看到当前分区决定
        self.assertEqual(nf["zone"]["topology"], Topology.DIVIDED.value)
        self.assertTrue(any(s["reason_code"] == BLOCK_NO_ROLE
                            for s in rev["trace"]["safety_switches"]))
        # 改回情节产生 STALE 封禁且公共继续
        stale = [d for d in revert["trace"]["decisions"]
                 if not d["allowed"] and d["reason_code"] == BLOCK_STALE_GENERATION]
        self.assertTrue(stale)
        self.assertTrue(any(
            d["allowed"] and d["classification"] == PUBLIC
            and d["at"] >= "2026-12-08T09:05"
            for d in revert["trace"]["decisions"]))
        # 所有运行零不变量违规
        for run in (base, mut, rev, revert):
            self.assertEqual(run["invariant_errors"], [])

    def test_verification_writes_real_artifacts_and_all_checks_pass(self):
        with tempfile.TemporaryDirectory() as td:
            report = run_verification(td)
            failed = [c for c in report["checks"] if not c["ok"]]
            self.assertEqual(failed, [], msg=json.dumps(failed, ensure_ascii=False))
            self.assertTrue(report["all_passed"])
            names = [
                "verification.json", "verification_report.md",
                "partition_storyboard.svg", "partition_sim.html",
                "trace_main_baseline.json",
                "trace_main_report_mutation.json",
                "trace_main_revoke_mutation.json", "trace_revert.json",
                "trace_main.txt", "trace_revert.txt",
            ]
            for name in names:
                p = Path(td) / name
                self.assertTrue(p.exists() and p.stat().st_size > 0,
                                msg=f"缺少产物 {name}")
            # 故事板 SVG 是合法 XML，且包含关键分区文案
            ET.parse(Path(td) / "partition_storyboard.svg")
            story = (Path(td) / "partition_storyboard.svg").read_text("utf-8")
            self.assertIn("隔断到位", story)
            self.assertIn("位置不确定", story)
            # HTML 播放器自包含、内嵌数据与中文屏名
            page = (Path(td) / "partition_sim.html").read_text("utf-8")
            self.assertIn('id="steps-data"', page)
            self.assertIn("北室私密屏", page)
            self.assertIn("自动播放", page)
            vj = json.loads((Path(td) / "verification.json").read_text("utf-8"))
            self.assertTrue(all(c["ok"] for c in vj["checks"]))
            # 基线每一帧面板 SVG 都可解析
            base = json.loads(
                (Path(td) / "trace_main_baseline.json").read_text("utf-8"))
            for i, step in enumerate(base["steps"]):
                ET.fromstring(render_panel_svg(step, i))
            # 文本轨迹记录了回单核对与封禁码
            txt = (Path(td) / "trace_main.txt").read_text("utf-8")
            self.assertIn("范围证据", txt)
            self.assertIn("BLOCK_PRIVATE_TO_SHARED", txt)
            self.assertIn("BLOCK_CROSS_ZONE", txt)


if __name__ == "__main__":
    unittest.main()
