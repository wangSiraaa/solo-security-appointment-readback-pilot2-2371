"""匿名消防演练清点：版本化范围、权限、封账、异议与匿名核验测试。"""

import unittest
from dataclasses import replace
from datetime import timedelta

from caldesk.rollcall import (
    AuthorityGrant,
    AuthorityRegistry,
    CompatibilityError,
    ConclusionStatus,
    ExternalCountPortal,
    AuthorizationError as RollcallAuthorizationError,
    MaterialError,
    Placement,
    PlacementManifest,
    PublicVerificationEntry,
    RecontactGate,
    RecontactLimitError,
    RecountMaterial,
    RollCallLedger,
    RollcallError,
    Role,
    SealService,
    CheckInRecord,
)
from caldesk.scenario import build_world
from caldesk.ical import ICalendarReader
from caldesk.time_utils import local


T_PREPARED = local(2026, 12, 7, 11, 10)
T_SIGNED = local(2026, 12, 7, 11, 20)
T_PUBLISHED = local(2026, 12, 7, 11, 30)
T_LATER = local(2026, 12, 7, 12, 0)


def grant(grant_id: str, principal: str, role: Role, zones,
          valid_from=local(2026, 12, 1, 0, 0),
          valid_until=local(2026, 12, 31, 23, 59),
          revoked_at=None) -> AuthorityGrant:
    return AuthorityGrant(
        grant_id=grant_id, principal_id=principal, role=role,
        zone_ids=tuple(zones), valid_from=valid_from,
        valid_until=valid_until, revoked_at=revoked_at)


def make_registry(zones=("接待室A",), liaison_zones=("接待室A",)) -> AuthorityRegistry:
    return AuthorityRegistry([
        grant("G-LEAD", "lead-zhou", Role.LEAD, zones),
        grant("G-PUBLISHER", "pub-lin", Role.PUBLISHER, zones),
        grant("G-AUDITOR", "auditor-he", Role.AUDITOR, zones),
        grant("G-LIAISON", "liaison-wai", Role.LIAISON, liaison_zones),
        grant("G-LIAISON-B", "liaison-b", Role.LIAISON, ("接待室B",)),
    ])


def make_placement(zone: str = "接待室A", key: str = "sess-drill-1",
                   day: int = 7, hour: int = 10) -> Placement:
    start = local(2026, 12, day, hour, 0)
    return Placement(session_key=key, zone_id=zone, start=start,
                     end=start + timedelta(hours=1))


def make_manifest(placements=("A",), round_id: str = "DRILL-01",
                  stage_id: str = "STAGE-AM",
                  observed_at=local(2026, 12, 7, 9, 0)) -> PlacementManifest:
    items = []
    for index, zone in enumerate(placements):
        items.append(make_placement(zone=zone, key=f"sess-{zone}",
                                    day=7, hour=10 + index))
    return PlacementManifest.create(round_id, stage_id, items, observed_at)


def make_material(scope, *, expected: int = 24, material_id: str | None = None,
                  collector: str = "lead-zhou",
                  recounted_at=local(2026, 12, 7, 11, 5),
                  tokens: int | None = None) -> RecountMaterial:
    count = expected if tokens is None else tokens
    records = [
        CheckInRecord(
            token=f"SIM-{scope.zone_id}-{index + 1:03d}",
            zone_id=scope.zone_id, stage_id=scope.stage_id,
            checked_in_at=local(2026, 12, 7, 9, 50)
            + timedelta(seconds=index * 7))
        for index in range(count)
    ]
    ledger = RollCallLedger(scope.round_id, scope.stage_id,
                            scope.zone_id, records)
    return ledger.build_material(
        material_id=material_id or f"MAT-{scope.zone_id}-1",
        placement_digest=scope.placement_digest,
        expected_count=expected, recounted_at=recounted_at,
        collector_id=collector)


def seal_zone(service: SealService, registry: AuthorityRegistry,
              zone: str = "接待室A", *, conclusion_id: str = "CONC-A",
              manifest: PlacementManifest | None = None,
              material: RecountMaterial | None = None,
              signer: str = "lead-zhou", publisher: str = "pub-lin",
              times=(T_PREPARED, T_SIGNED, T_PUBLISHED)):
    manifest = manifest or make_manifest([zone])
    service.register_manifest(manifest)
    scope = service.create_scope(
        round_id=manifest.round_id, stage_id=manifest.stage_id, zone_id=zone,
        responsible_id=signer, created_at=times[0], manifest=manifest,
        scope_id=f"SCOPE-{conclusion_id}")
    material = material or make_material(scope)
    return service.seal_stage_conclusion(
        conclusion_id=conclusion_id, scope=scope, material=material,
        prepared_by=signer, prepared_at=times[0], signer_id=signer,
        signed_at=times[1], publisher_id=publisher, published_at=times[2])


class RollcallSealTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = make_registry()
        self.service = SealService(self.registry)
        self.portal = ExternalCountPortal(self.service)
        self.verifier = PublicVerificationEntry(self.service)

    def test_authorized_liaison_gets_aggregate_only_and_verification_covers_zone(self):
        record = seal_zone(self.service, self.registry)

        views = self.portal.list_conclusions("liaison-wai", at=T_LATER)
        self.assertEqual(len(views), 1)
        view = views[0]
        self.assertEqual((view.conclusion_id, view.zone_id),
                         ("CONC-A", "接待室A"))
        self.assertEqual((view.expected_count, view.present_count,
                          view.missing_count), (24, 24, 0))
        self.assertTrue(view.signature_valid)

        payload = view.to_dict()
        serialized = str(payload)
        self.assertNotIn("records", payload)
        self.assertNotIn("CheckInRecord", serialized)
        self.assertNotIn("SIM-接待室A", serialized)
        self.assertNotIn("checked_in_at", serialized)

        receipt = self.verifier.verify("CONC-A", at=T_LATER)
        self.assertTrue(receipt.current_sealable)
        self.assertTrue(receipt.signature_valid)
        self.assertTrue(receipt.authority_valid_at_signing)
        self.assertTrue(receipt.publication_valid)
        self.assertEqual(receipt.coverage_zones, ("接待室A",))
        self.assertEqual(receipt.zone_id, "接待室A")

        manifest = self.verifier.export_manifest("CONC-A")
        self.assertNotIn("records", manifest["conclusion"])
        self.assertEqual(manifest["verification"]["current_sealable"], True)

        # 篡改计数后证书签名必须失效。
        tampered = replace(record.certificate, present_count=23,
                           missing_count=1)
        self.assertFalse(self.service.verify_certificate(tampered))

    def test_liaison_without_zone_authority_cannot_read_conclusion(self):
        seal_zone(self.service, self.registry)
        with self.assertRaises(RollcallAuthorizationError):
            self.portal.get_conclusion("liaison-b", "CONC-A", at=T_LATER)
        with self.assertRaises(RollcallAuthorizationError):
            self.portal.list_conclusions("liaison-nobody", at=T_LATER)

    def test_revoked_signer_cannot_continue_signing_unpublished_draft(self):
        manifest = make_manifest(["接待室A"])
        scope = self.service.create_scope(
            round_id=manifest.round_id, stage_id=manifest.stage_id,
            zone_id="接待室A", responsible_id="lead-zhou",
            created_at=T_PREPARED, manifest=manifest)
        material = make_material(scope)
        draft = self.service.prepare_draft(
            conclusion_id="CONC-DRAFT", scope=scope, material=material,
            prepared_by="lead-zhou", prepared_at=T_PREPARED)

        self.registry.revoke_principal_role(
            "lead-zhou", Role.LEAD, at=local(2026, 12, 7, 11, 15),
            zone_id="接待室A", reason="签权被撤")

        with self.assertRaises(RollcallAuthorizationError):
            self.service.sign_draft(draft.draft_id, "lead-zhou", T_SIGNED)
        self.assertEqual(self.service.conclusions, {})
        self.assertIn(draft.draft_id, self.service.drafts)

    def test_publisher_authority_and_pending_revocation_are_enforced(self):
        manifest = make_manifest(["接待室A"])
        scope = self.service.create_scope(
            round_id=manifest.round_id, stage_id=manifest.stage_id,
            zone_id="接待室A", responsible_id="lead-zhou",
            created_at=T_PREPARED, manifest=manifest)
        material = make_material(scope)
        draft = self.service.prepare_draft(
            conclusion_id="CONC-PENDING", scope=scope, material=material,
            prepared_by="lead-zhou", prepared_at=T_PREPARED)
        record = self.service.sign_draft(draft.draft_id, "lead-zhou", T_SIGNED)
        self.assertEqual(record.status, ConclusionStatus.SIGNED)

        with self.assertRaises(RollcallAuthorizationError):
            self.service.publish("CONC-PENDING", publisher_id="pub-unknown",
                                 published_at=T_PUBLISHED)
        self.assertEqual(record.status, ConclusionStatus.SIGNED)

        self.service.revoke_pending(
            "CONC-PENDING", auditor_id="auditor-he",
            at=local(2026, 12, 7, 11, 25), reason="待外发版本材料存疑")
        self.assertEqual(record.status, ConclusionStatus.REVOKED)
        with self.assertRaises(Exception):
            self.service.publish("CONC-PENDING", publisher_id="pub-lin",
                                 published_at=local(2026, 12, 7, 11, 35))

        receipt = self.verifier.verify("CONC-PENDING")
        self.assertFalse(receipt.current_sealable)
        self.assertTrue(receipt.signature_valid)
        self.assertEqual(receipt.status, "REVOKED")

    def test_room_change_after_seal_forces_recount_and_old_version_is_only_history(self):
        old_manifest = PlacementManifest.create(
            "DRILL-MOVE", "STAGE-AM",
            [make_placement("接待室A", key="session-moving", day=7)],
            local(2026, 12, 7, 9, 0))
        old_scope = self.service.create_scope(
            round_id="DRILL-MOVE", stage_id="STAGE-AM", zone_id="接待室A",
            responsible_id="lead-zhou", created_at=T_PREPARED,
            manifest=old_manifest, scope_id="SCOPE-OLD-A")
        old_material = make_material(old_scope, material_id="MAT-OLD-A")
        old_record = self.service.seal_stage_conclusion(
            conclusion_id="CONC-MOVING", scope=old_scope,
            material=old_material, prepared_by="lead-zhou",
            prepared_at=T_PREPARED, signer_id="lead-zhou",
            signed_at=T_SIGNED, publisher_id="pub-lin",
            published_at=T_PUBLISHED)

        old_receipt = self.verifier.verify("CONC-MOVING", at=T_LATER)
        self.assertTrue(old_receipt.current_sealable)

        # 已生效的新房位 A -> C；同一稳定场次标识迁移到 C。
        self.registry.add_grant(grant("G-LEAD-C", "lead-zhou", Role.LEAD,
                                      ["接待室C"]))
        self.registry.add_grant(grant("G-PUB-C", "pub-lin", Role.PUBLISHER,
                                      ["接待室C"]))
        self.registry.add_grant(grant("G-AUD-C", "auditor-he", Role.AUDITOR,
                                      ["接待室C"]))
        self.registry.add_grant(grant("G-LIA-C", "liaison-wai",
                                       Role.LIAISON, ["接待室C"]))
        new_manifest = PlacementManifest.create(
            "DRILL-MOVE", "STAGE-AM",
            [make_placement("接待室C", key="session-moving", day=8)],
            local(2026, 12, 8, 9, 0))
        stale = self.service.synchronize_placements(
            new_manifest, at=local(2026, 12, 8, 11, 0))
        self.assertEqual([r.conclusion_id for r in stale], ["CONC-MOVING"])
        self.assertEqual(old_record.status, ConclusionStatus.SUPERSEDED)

        old_receipt_after = self.verifier.verify("CONC-MOVING")
        self.assertEqual(old_receipt_after.status, "SUPERSEDED")
        self.assertTrue(old_receipt_after.signature_valid)
        self.assertTrue(old_receipt_after.authority_valid_at_signing)
        self.assertFalse(old_receipt_after.placement_current)
        self.assertFalse(old_receipt_after.current_sealable)

        # 旧版可按联络席对 A 的授权回查，但它不再出现在现行结论列表。
        history_view = self.portal.get_history_version(
            "liaison-wai", "CONC-MOVING", 1, at=local(2026, 12, 8, 12, 0))
        self.assertEqual(history_view.status, "SUPERSEDED")
        with self.assertRaises(RollcallError):
            self.portal.get_conclusion(
                "liaison-wai", "CONC-MOVING",
                at=local(2026, 12, 8, 12, 0))

        # 在新房位 C 重新复点并签发。
        new_scope = self.service.create_scope(
            round_id="DRILL-MOVE", stage_id="STAGE-AM", zone_id="接待室C",
            responsible_id="lead-zhou", created_at=local(2026, 12, 8, 11, 10),
            manifest=new_manifest, scope_id="SCOPE-NEW-C")
        new_material = make_material(new_scope, expected=22,
                                     material_id="MAT-NEW-C",
                                     recounted_at=local(2026, 12, 8, 11, 5))
        new_record = self.service.seal_stage_conclusion(
            conclusion_id="CONC-NEW-C", scope=new_scope,
            material=new_material, prepared_by="lead-zhou",
            prepared_at=local(2026, 12, 8, 11, 10),
            signer_id="lead-zhou", signed_at=local(2026, 12, 8, 11, 20),
            publisher_id="pub-lin", published_at=local(2026, 12, 8, 11, 30))

        new_receipt = self.verifier.verify("CONC-NEW-C")
        self.assertTrue(new_receipt.current_sealable)
        self.assertEqual(new_receipt.coverage_zones, ("接待室C",))
        self.assertEqual(new_record.certificate.present_count, 22)

        current_views = self.portal.list_conclusions(
            "liaison-wai", at=local(2026, 12, 8, 12, 0))
        self.assertEqual([v.conclusion_id for v in current_views],
                         ["CONC-NEW-C"])

    def test_objection_suspends_then_reject_reinstates_and_uphold_revokes(self):
        seal_zone(self.service, self.registry)
        auditor_at = local(2026, 12, 7, 13, 0)

        self.service.suspend_for_objection(
            "CONC-A", auditor_id="auditor-he", at=auditor_at,
            reason="有模拟人员对计数提出异议", objector_id="sim-observer-1")
        self.assertEqual(
            self.verifier.verify("CONC-A").status, "SUSPENDED")
        self.assertEqual(self.portal.list_conclusions("liaison-wai",
                                                      at=T_LATER), [])
        with self.assertRaises(RollcallAuthorizationError):
            self.service.suspend_for_objection(
                "CONC-A", auditor_id="liaison-wai",
                at=auditor_at, reason="越权")

        self.service.resolve_objection(
            "CONC-A", auditor_id="auditor-he",
            at=local(2026, 12, 7, 14, 0), uphold=False,
            resolution="复点台账一致，异议不成立")
        self.assertEqual(
            self.verifier.verify("CONC-A").status, "PUBLISHED")
        self.assertEqual(len(self.portal.list_conclusions("liaison-wai",
                                                          at=T_LATER)), 1)

        self.service.suspend_for_objection(
            "CONC-A", auditor_id="auditor-he",
            at=local(2026, 12, 7, 15, 0), reason="复核发现区域覆盖错误")
        self.service.resolve_objection(
            "CONC-A", auditor_id="auditor-he",
            at=local(2026, 12, 7, 16, 0), uphold=True,
            resolution="异议成立，撤销错误外发版本")
        receipt = self.verifier.verify("CONC-A")
        self.assertEqual(receipt.status, "REVOKED")
        self.assertFalse(receipt.current_sealable)
        self.assertTrue(receipt.signature_valid)

    def test_incompatible_zone_claims_block_full_coverage_but_zone_seals_remain(self):
        registry = AuthorityRegistry([
            grant("G-LEAD", "lead-zhou", Role.LEAD,
                  ["接待室A", "接待室B"]),
            grant("G-PUB", "pub-lin", Role.PUBLISHER,
                  ["接待室A", "接待室B"]),
            grant("G-AUD", "auditor-he", Role.AUDITOR,
                  ["接待室A", "接待室B"]),
        ])
        service = SealService(registry)
        verifier = PublicVerificationEntry(service)

        manifest_a = PlacementManifest.create(
            "DRILL-CONFLICT", "STAGE",
            [make_placement("接待室A", key="shared-session", day=7)],
            T_PREPARED)
        manifest_b = PlacementManifest.create(
            "DRILL-CONFLICT", "STAGE",
            [make_placement("接待室B", key="shared-session", day=7, hour=11)],
            T_PREPARED)
        scope_a = service.create_scope(
            round_id="DRILL-CONFLICT", stage_id="STAGE", zone_id="接待室A",
            responsible_id="lead-zhou", created_at=T_PREPARED,
            manifest=manifest_a, scope_id="SCOPE-CONF-A")
        scope_b = service.create_scope(
            round_id="DRILL-CONFLICT", stage_id="STAGE", zone_id="接待室B",
            responsible_id="lead-zhou", created_at=T_PREPARED,
            manifest=manifest_b, scope_id="SCOPE-CONF-B")
        material_a = make_material(scope_a, expected=10,
                                   material_id="MAT-CONF-A")
        service.seal_stage_conclusion(
            conclusion_id="CONF-A", scope=scope_a, material=material_a,
            prepared_by="lead-zhou", prepared_at=T_PREPARED,
            signer_id="lead-zhou", signed_at=T_SIGNED,
            publisher_id="pub-lin", published_at=T_PUBLISHED)
        material_b = make_material(scope_b, expected=12,
                                   material_id="MAT-CONF-B")
        service.seal_stage_conclusion(
            conclusion_id="CONF-B", scope=scope_b, material=material_b,
            prepared_by="lead-zhou", prepared_at=T_PREPARED,
            signer_id="lead-zhou", signed_at=T_SIGNED,
            publisher_id="pub-lin", published_at=T_PUBLISHED)

        report = service.compatibility_report(
            "DRILL-CONFLICT", "STAGE",
            required_zones=["接待室A", "接待室B", "接待室C"])
        self.assertFalse(report.ok)
        self.assertTrue(any("同时被区域" in conflict for conflict in report.conflicts),
                        report.conflicts)
        self.assertTrue(any("缺少合规区域结论" in conflict
                            for conflict in report.conflicts), report.conflicts)
        with self.assertRaises(CompatibilityError):
            service.issue_full_coverage(
                declaration_id="FULL-BAD", round_id="DRILL-CONFLICT",
                stage_id="STAGE", reviewer_id="auditor-he",
                reviewed_at=T_LATER,
                required_zones=["接待室A", "接待室B", "接待室C"])

        # 两个合规（但彼此不相容）的区域结论仍各自可验证。
        for conclusion_id in ("CONF-A", "CONF-B"):
            receipt = verifier.verify(conclusion_id)
            self.assertTrue(receipt.signature_valid)
            self.assertEqual(receipt.status, "PUBLISHED")

    def test_compatible_disjoint_zones_can_issue_one_full_coverage_declaration(self):
        registry = make_registry(zones=("接待室A", "接待室B"),
                                 liaison_zones=("接待室A", "接待室B"))
        service = SealService(registry)
        manifest = PlacementManifest.create(
            "DRILL-FULL", "STAGE",
            [make_placement("接待室A", key="sess-a", day=7, hour=9),
             make_placement("接待室B", key="sess-b", day=7, hour=10)],
            T_PREPARED)
        seal_zone(service, registry, "接待室A", conclusion_id="FULL-A",
                  manifest=manifest)
        # seal_zone 为 A 注册了同一 manifest；为 B 用同一 manifest 建范围。
        scope_b = service.create_scope(
            round_id="DRILL-FULL", stage_id="STAGE", zone_id="接待室B",
            responsible_id="lead-zhou", created_at=T_PREPARED,
            manifest=manifest, scope_id="SCOPE-FULL-B")
        material_b = make_material(scope_b, expected=18,
                                   material_id="MAT-FULL-B")
        service.seal_stage_conclusion(
            conclusion_id="FULL-B", scope=scope_b, material=material_b,
            prepared_by="lead-zhou", prepared_at=T_PREPARED,
            signer_id="lead-zhou", signed_at=T_SIGNED,
            publisher_id="pub-lin", published_at=T_PUBLISHED)

        report = service.compatibility_report(
            "DRILL-FULL", "STAGE", required_zones=["接待室A", "接待室B"])
        self.assertTrue(report.ok, report.conflicts)
        declaration = service.issue_full_coverage(
            declaration_id="FULL-DECL-1", round_id="DRILL-FULL",
            stage_id="STAGE", reviewer_id="auditor-he", reviewed_at=T_LATER,
            required_zones=["接待室A", "接待室B"])
        self.assertEqual(declaration.zone_ids, ("接待室A", "接待室B"))
        self.assertEqual((declaration.expected_total,
                          declaration.present_total,
                          declaration.missing_total), (42, 42, 0))
        self.assertTrue(service.verify_declaration(declaration))

    def test_material_hash_and_count_tampering_is_rejected(self):
        manifest = make_manifest(["接待室A"])
        scope = self.service.create_scope(
            round_id=manifest.round_id, stage_id=manifest.stage_id,
            zone_id="接待室A", responsible_id="lead-zhou",
            created_at=T_PREPARED, manifest=manifest)
        material = make_material(scope)
        tampered = replace(material, counted_count=material.counted_count + 1)
        with self.assertRaises(MaterialError):
            self.service.prepare_draft(
                conclusion_id="CONC-BAD-MAT", scope=scope,
                material=tampered, prepared_by="lead-zhou",
                prepared_at=T_PREPARED)

    def test_late_move_message_allows_only_one_recontact(self):
        gate = RecontactGate()
        calls = []

        def contact_lead():
            calls.append("contacted")
            return "负责人确认已迁入接待室A"

        result = gate.request_once("MSG-LATE-MOVE-1", T_LATER, contact_lead)
        self.assertEqual(result, "负责人确认已迁入接待室A")
        self.assertEqual(calls, ["contacted"])
        with self.assertRaises(RecontactLimitError):
            gate.request_once("MSG-LATE-MOVE-1", T_LATER, contact_lead)
        self.assertEqual(calls, ["contacted"])

    def test_booking_room_transfer_feeds_anonymous_placement_scope(self):
        """与 known_issues/room.py 和外借公报对读：审计范围必须取自新屋位。"""
        world = build_world()
        rid = local(2026, 11, 18, 10, 0)
        target_start = local(2026, 11, 5, 16, 0)
        receipt = world.engine.reschedule_instance(
            "north-biweekly", rid, target_start, "接待室A",
            moment=local(2026, 11, 1, 9, 0))
        self.assertEqual(receipt.new_room, "接待室A")

        ics = world.lender.export()
        roots = ICalendarReader().parse(ics)
        events = [c for c in ICalendarReader()._all_components(roots)
                  if c["_name"] == "VEVENT"]
        target_locations = []
        for event in events:
            props = {key: value for key, _, value in event["_props"]}
            if props.get("DTSTART") == "20261105T210000Z":
                target_locations.append(props["LOCATION"])
        self.assertEqual(target_locations, ["接待室A"])

        series = world.north.get("north-biweekly")
        override = series.override_for(rid)
        self.assertIsNotNone(override)
        placement = Placement(
            session_key="north-biweekly-original-20261118",
            zone_id=override.room.name, start=override.new_start,
            end=override.new_start + (series.end - series.start),
            revision=series.sequence)
        manifest = PlacementManifest.create(
            "DRILL-CALDESK", "STAGE-NOV5-PM", [placement],
            local(2026, 11, 2, 9, 0))
        self.assertEqual(manifest.zones(), ("接待室A",))
        self.assertEqual(manifest.session_zone(
            "north-biweekly-original-20261118"), "接待室A")


if __name__ == "__main__":
    unittest.main()
