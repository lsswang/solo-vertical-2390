"""Tests for real execution-cost decomposition and the public cost archive."""

from __future__ import annotations

import unittest
from decimal import Decimal

from rebalance_desk.archive_demo import (
    ALPHA_SPECIMEN,
    BOUNDARY_REVISION,
    BOUNDARY_SPECIMEN,
    GRANT_A,
    GRANT_B,
    build_corrected_boundary_batch,
    run_archive_lifecycle,
)
from rebalance_desk.cost_breakdown import (
    CostSourceError,
    decompose_batch,
    recompute_fee_from_parameters,
    verify_recomputation_without_logs,
)
from rebalance_desk.model import D
from rebalance_desk.public_archive import (
    ConsentStatus,
    GrantState,
    PublicArchiveError,
    SpecimenState,
    VersionState,
)
from rebalance_desk.scenarios import run_alpha_main, run_boundary_jitter


class CostBreakdownTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.alpha, cls.alpha_ctx = run_alpha_main()
        cls.boundary, cls.boundary_ctx = run_boundary_jitter()
        cls.alpha_snapshots = {
            s.snapshot_id: s for s in cls.alpha_ctx["store"].all()
        }
        cls.boundary_snapshots = {
            s.snapshot_id: s for s in cls.boundary_ctx["store"].all()
        }

    def test_alpha_batch_splits_fees_and_shortfall_from_round_quotes(self) -> None:
        batch = decompose_batch(
            self.alpha["fills"], self.alpha_snapshots,
            ledger_events=self.alpha["ledger_events"],
        )
        self.assertEqual(batch.portfolio_id, "P-TEACH-ALPHA")
        self.assertEqual(batch.leg_count, 2)
        self.assertEqual(batch.fees_total, D("4.00"))
        self.assertEqual(batch.shortfall_total, D("6.00"))
        self.assertEqual(batch.total_execution_cost, D("10.00"))
        self.assertEqual(batch.gross_notional, D("20000.00"))
        sell, buy = batch.legs
        self.assertEqual((sell.instrument_id, sell.side), ("NT_LONG", "SELL"))
        self.assertEqual(sell.execution_price, sell.quote_bid)
        self.assertEqual(buy.execution_price, buy.quote_ask)
        # Every leg is anchored to its own round; data_as_of == fill timestamp.
        for leg in batch.legs:
            self.assertEqual(leg.timestamp, leg.data_as_of)

    def test_boundary_single_leg_cost(self) -> None:
        batch = decompose_batch(
            self.boundary["real_fills"], self.boundary_snapshots,
            ledger_events=self.boundary["ledger_events"],
        )
        self.assertEqual(batch.leg_count, 1)
        leg = batch.legs[0]
        self.assertEqual((leg.instrument_id, leg.side), ("CI_BOUND", "BUY"))
        self.assertEqual(leg.fee, D("1.94"))
        self.assertEqual(leg.shortfall_total, D("4.00"))
        self.assertEqual(leg.total_cost, D("5.94"))

    def test_foreign_snapshot_is_rejected_no_later_price(self) -> None:
        fill = self.alpha["fills"][0]
        foreign = self.alpha_snapshots["S-ALPHA-T1"]
        with self.assertRaises(CostSourceError):
            decompose_batch([fill], {"S-ALPHA-T2": foreign})

    def test_tampered_execution_price_is_rejected(self) -> None:
        fill = dict(self.boundary["real_fills"][0])
        fill["execution_price"] = "97.99"  # a price not on the round's quote
        with self.assertRaises(CostSourceError):
            decompose_batch([fill], self.boundary_snapshots)

    def test_parameter_only_recompute_matches_every_leg(self) -> None:
        batch = decompose_batch(
            self.alpha["fills"], self.alpha_snapshots,
            ledger_events=self.alpha["ledger_events"],
        )
        for leg in batch.legs:
            check = verify_recomputation_without_logs(leg)
            self.assertEqual(check["recomputed_fee"], leg.fee)
            self.assertEqual(check["recomputed_shortfall"], leg.shortfall_total)
        # Pure-parameter helper agrees with the desk's fee formula.
        self.assertEqual(
            recompute_fee_from_parameters(
                lots=1, lot_size=100, execution_price="97.04", fee_rate="0.0002"
            ),
            D("1.94"),
        )

    def test_corrected_rate_changes_only_the_fee_not_the_shortfall(self) -> None:
        original = decompose_batch(
            self.boundary["real_fills"], self.boundary_snapshots,
        )
        corrected, corrected_fee = build_corrected_boundary_batch(original)
        self.assertEqual(corrected_fee, D("2.91"))
        self.assertEqual(corrected.fees_total, D("2.91"))
        self.assertEqual(corrected.shortfall_total, original.shortfall_total)
        self.assertEqual(corrected.total_execution_cost, D("6.91"))


class PublicArchiveLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.result = run_archive_lifecycle()
        cls.archive = cls.result["archive"]

    def test_only_alpha_enters_the_first_release(self) -> None:
        v1 = self.result["v1"]
        self.assertEqual(v1.included_specimen_ids, (ALPHA_SPECIMEN,))
        excluded = {item["specimen_id"]: item for item in v1.excluded}
        self.assertIn(BOUNDARY_SPECIMEN, excluded)
        self.assertEqual(excluded[BOUNDARY_SPECIMEN]["state"], SpecimenState.PENDING.value)
        self.assertIn("CONDITIONAL", excluded[BOUNDARY_SPECIMEN]["reason"])
        self.assertEqual(
            v1.retained_totals["published_version_totals"]["fees_total"], "4.00"
        )

    def test_withdrawal_invalidates_one_item_without_touching_alpha(self) -> None:
        specimens = self.archive.specimens
        self.assertEqual(
            specimens[BOUNDARY_SPECIMEN].state, SpecimenState.INVALIDATED
        )
        self.assertEqual(
            specimens[BOUNDARY_SPECIMEN].consent, ConsentStatus.WITHDRAWN
        )
        self.assertEqual(specimens[ALPHA_SPECIMEN].state, SpecimenState.ELIGIBLE)

    def test_fee_correction_hashes_differently_and_revises_in_v2(self) -> None:
        v2 = self.result["v2"]
        self.assertIn(BOUNDARY_REVISION, v2.included_specimen_ids)
        old = self.archive.specimens[BOUNDARY_SPECIMEN]
        new = self.archive.specimens[BOUNDARY_REVISION]
        self.assertNotEqual(old.content_sha256, new.content_sha256)
        self.assertEqual(new.revision_of, BOUNDARY_SPECIMEN)
        self.assertEqual(new.batch["fees_total"], "2.91")
        states = [v.state for v in self.archive.versions]
        self.assertEqual(states[0], VersionState.SUPERSEDED)
        self.assertEqual(states[-1], VersionState.CURRENT)

    def test_retained_totals_keep_v1_and_accumulate_v2(self) -> None:
        v1, v2 = self.archive.versions
        self.assertEqual(
            v2.retained_totals["retained_from_prior_versions"]["version"], v1.version
        )
        totals = v2.retained_totals["published_version_totals"]
        self.assertEqual(totals["fees_total"], "6.91")
        self.assertEqual(totals["total_execution_cost"], "16.91")
        # v1's own frozen totals are unchanged after the correction.
        self.assertEqual(
            v1.retained_totals["published_version_totals"]["fees_total"], "4.00"
        )

    def test_one_grant_scope_revoked_other_scope_and_reviewer_survive(self) -> None:
        grant_a = self.archive.grants[GRANT_A]
        self.assertEqual(grant_a.state, GrantState.SCOPE_REVOKED)
        self.assertIn(ALPHA_SPECIMEN, grant_a.scopes)
        self.assertNotIn(BOUNDARY_REVISION, grant_a.scopes)
        grant_b = self.archive.grants[GRANT_B]
        self.assertEqual(grant_b.state, GrantState.WINDOW_CLOSED)
        effective = {g["grant_id"]: g for g in self.result["v2"].grants_effective}
        self.assertEqual(
            effective[GRANT_A]["effective_scopes"], [ALPHA_SPECIMEN]
        )
        self.assertEqual(effective[GRANT_B]["effective_scopes"], [])

    def test_manifests_are_chained_and_audit_log_is_tamper_evident(self) -> None:
        v1, v2 = self.archive.versions
        self.assertIsNone(v1.predecessor_manifest_sha256)
        self.assertEqual(v2.predecessor_manifest_sha256, v1.manifest_sha256)
        self.assertTrue(self.archive.verify_audit_chain())
        events = [entry["event"] for entry in self.archive.audit_log]
        for expected in (
            "CAPITAL_FLOW_REJECTED_AS_COST",
            "SPECIMEN_REGISTERED",
            "TRUSTEE_GRANT_ISSUED",
            "VERSION_PUBLISHED",
            "CONTRIBUTION_WITHDRAWN",
            "SPECIMEN_REVALIDATED_ON_ARRIVAL",
            "GRANT_SCOPE_TRANSFERRED",
            "GRANT_SCOPE_REVOKED",
            "RESOURCE_WINDOW_CLOSED",
            "SYNTHETIC_SAMPLE_DONATED",
        ):
            self.assertIn(expected, events)

    def test_synthetic_bucket_only_accepts_contributable_public_specimens(self) -> None:
        with self.assertRaises(PublicArchiveError):
            self.archive.donate_synthetic(BOUNDARY_SPECIMEN, "2026-12-06T12:00:00+08:00")
        samples = self.archive.synthetic_samples
        sources = {sample.derived_from_specimen for sample in samples.values()}
        self.assertEqual(sources, {ALPHA_SPECIMEN, BOUNDARY_REVISION})
        for sample in samples.values():
            self.assertNotIn("P-TEACH", sample.portfolio_pseudonym)
            self.assertNotIn("P-BOUNDARY", sample.portfolio_pseudonym)

    def test_capital_inflows_cannot_register_as_specimens(self) -> None:
        from rebalance_desk.archive_demo import build_real_batches

        batches = build_real_batches()
        # Simulate a batch that still carries an external inflow.
        polluted = batches["alpha_batch"]
        object.__setattr__(polluted, "external_cash_excluded", D("80000.00"))
        with self.assertRaises(PublicArchiveError):
            self.archive.register_specimen(
                "SPEC-MUST-FAIL", polluted,
                at="2026-12-06T12:00:00+08:00",
                consent=ConsentStatus.CONTRIBUTED, line_public=True,
            )


class FrozenPackageRouteTests(unittest.TestCase):
    def test_route_a_freezes_scope_and_detects_later_revision(self) -> None:
        from rebalance_desk.frozen_package import (
            freeze_manifest,
            verify_frozen_package,
        )

        result = run_archive_lifecycle()
        archive = result["archive"]
        v1_package = freeze_manifest(
            result["v1"], archive.specimens,
            package_id="FREEZE-V1-001",
            change_note="首次冻结：稳住 v1 已承诺的 Alpha 聚合范围；后续变化另发新包。",
        )
        self.assertEqual(v1_package.aggregation_scope, (ALPHA_SPECIMEN,))
        self.assertEqual(v1_package.totals["fees_total"], "4.00")
        # The v1 freeze stays valid because the Alpha specimen is never rewritten.
        self.assertTrue(verify_frozen_package(v1_package, archive.specimens))

        v2_package = freeze_manifest(
            result["v2"], archive.specimens,
            package_id="FREEZE-V2-001",
            change_note="变更说明：加入 Boundary 修订件并记录单份授权撤权。",
        )
        self.assertNotEqual(v1_package.package_sha256, v2_package.package_sha256)
        self.assertEqual(
            v2_package.aggregation_scope, (ALPHA_SPECIMEN, BOUNDARY_REVISION)
        )
        # A hypothetical tamper of a frozen specimen hash is detected.
        tampered = dict(archive.specimens)
        tampered[ALPHA_SPECIMEN] = type(archive.specimens[ALPHA_SPECIMEN])(
            **{
                **archive.specimens[ALPHA_SPECIMEN].as_dict(),
                "consent": archive.specimens[ALPHA_SPECIMEN].consent,
                "state": archive.specimens[ALPHA_SPECIMEN].state,
                "content_sha256": "0" * 64,
            }
        )
        self.assertFalse(verify_frozen_package(v1_package, tampered))


if __name__ == "__main__":
    unittest.main(verbosity=2)
