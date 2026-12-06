"""End-to-end governance lifecycle for the public execution-cost archive.

The two research accounts each carry exactly one fee batch:

* ``P-TEACH-ALPHA`` — two legs (sell NT_LONG, buy NT_SHORT) at 09:40, total
  fees 4.00 and shortfall 6.00; contribution active and its risk lines public;
* ``P-BOUNDARY-JITTER`` — one leg (buy CI_BOUND) at 10:10, fee 1.94 and
  shortfall 4.00; it arrives with only a *conditional* contribution and a
  non-public line, so it is held in PENDING and cannot enter the first release.

The narrative exercises both real lifecycle operations requested:

1. publish version v1, then invalidate one version-like candidate by
   withdrawing the conditional contribution (the old content stays retained);
2. restore the arriving sample after a fee correction (the corrected batch
   hashes differently) and revoke exactly one trustee grant scope, then
   publish v2.

All timestamps are fixed constants so the archive export is reproducible.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .artifacts import write_json
from .cost_breakdown import decompose_batch, recompute_fee_from_parameters
from .model import D
from .public_archive import (
    ConsentStatus,
    CostArchive,
)
from .scenarios import run_alpha_main, run_boundary_jitter

ARCHIVE_ID = "ARCH-PUBLIC-COST-20261206"
ALPHA_SPECIMEN = "SPEC-ALPHA-001"
BOUNDARY_SPECIMEN = "SPEC-BOUND-001"
BOUNDARY_REVISION = "SPEC-BOUND-002"
WINDOW_A = "WIN-REVIEW-A"
WINDOW_B = "WIN-REVIEW-B"
GRANT_A = "GRANT-TRUSTEE-A"
GRANT_B = "GRANT-TRUSTEE-B"

# Fixed governance clock (the trading day was 2026-12-04; governance is today).
T_REGISTER = "2026-12-06T09:00:00+08:00"
T_GRANT = "2026-12-06T09:15:00+08:00"
T_V1 = "2026-12-06T09:30:00+08:00"
T_WITHDRAW = "2026-12-06T10:00:00+08:00"
T_CORRECT = "2026-12-06T10:30:00+08:00"
T_REVOKE = "2026-12-06T10:45:00+08:00"
T_V2 = "2026-12-06T11:00:00+08:00"


def _snapshot_map(context: dict[str, Any]) -> dict[str, Any]:
    return {snapshot.snapshot_id: snapshot for snapshot in context["store"].all()}


def build_real_batches() -> dict[str, Any]:
    """Build the two real cost batches from actual paper fills and snapshots."""
    alpha, alpha_ctx = run_alpha_main()
    boundary, boundary_ctx = run_boundary_jitter()

    alpha_batch = decompose_batch(
        alpha["fills"],
        _snapshot_map(alpha_ctx),
        ledger_events=alpha["ledger_events"],
    )
    boundary_batch = decompose_batch(
        boundary["real_fills"],
        _snapshot_map(boundary_ctx),
        ledger_events=boundary["ledger_events"],
    )
    return {
        "alpha_batch": alpha_batch,
        "boundary_batch": boundary_batch,
    }


def build_corrected_boundary_batch(boundary_batch: Any) -> Any:
    """Recompute the boundary leg with the corrected rate held by the deliverer.

    The fee is rebuilt from parameters only (lot geometry, round's own ask,
    corrected rate); no decision or candidate log is opened.  The corrected
    fee 2.91 differs from the recorded 1.94, so the content hash changes and
    the revision is visible in the manifest chain.
    """
    leg = boundary_batch.legs[0]
    corrected_fee = recompute_fee_from_parameters(
        lots=leg.lots,
        lot_size=leg.lot_size,
        execution_price=leg.execution_price,
        fee_rate=D("0.0003"),
    )
    corrected_fill = {
        "fill_id": "FILL-0001",
        "session_id": "SESS-BOUND-20261204",
        "portfolio_id": "P-BOUNDARY-JITTER",
        "snapshot_id": "S-BOUND-T2",
        "plan_id": "PLAN-0003",
        "leg_id": "PLAN-0003-LEG-01",
        "timestamp": "2026-12-04T10:10:00+08:00",
        "side": "BUY",
        "instrument_id": "CI_BOUND",
        "lots": 1,
        "lot_size": 100,
        "units": 100,
        "ref_price": "97.00",
        "execution_price": "97.04",
        "gross": "9704.00",
        "fee": str(corrected_fee),
        "cash_delta": str(-(D("9704.00") + corrected_fee)),
        "depth_before_lots": 5,
        "depth_remaining_lots": 4,
        "status": "FILLED",
    }
    _, boundary_ctx = run_boundary_jitter()
    corrected = decompose_batch(
        [corrected_fill],
        _snapshot_map(boundary_ctx),
        fee_rates={"CI_BOUND": D("0.0003")},
    )
    return corrected, corrected_fee


def run_archive_lifecycle() -> dict[str, Any]:
    batches = build_real_batches()
    alpha_batch = batches["alpha_batch"]
    boundary_batch = batches["boundary_batch"]
    corrected_batch, corrected_fee = build_corrected_boundary_batch(boundary_batch)

    archive = CostArchive(ARCHIVE_ID)

    # Capital inflows from the flow-separation demo are not fees: the archive
    # refuses them and records the rejection in its chained audit log.
    archive.note_excluded_capital_flow(
        T_REGISTER, D("80000.00"), "EXTERNAL_CASH",
        "新预算 80,000 是外部现金流入，不能计入执行成本标本。",
    )
    archive.note_excluded_capital_flow(
        T_REGISTER, D("99000.00"), "EXTERNAL_POSITION",
        "中间追加 1,000 份票券按 99.00 计 99,000，是外部实物投入，不是费用。",
    )

    # --- registration -------------------------------------------------------
    archive.register_specimen(
        ALPHA_SPECIMEN, alpha_batch,
        at=T_REGISTER, consent=ConsentStatus.CONTRIBUTED, line_public=True,
    )
    boundary_specimen = archive.register_specimen(
        BOUNDARY_SPECIMEN, boundary_batch,
        at=T_REGISTER, consent=ConsentStatus.CONDITIONAL, line_public=False,
    )

    # --- trustee windows and grants (only one window survives to the end) ---
    archive.open_window(WINDOW_A, T_GRANT)
    archive.open_window(WINDOW_B, T_GRANT)
    archive.add_grant(
        GRANT_A, "TRUSTEE-REVIEWER-A", WINDOW_A,
        [ALPHA_SPECIMEN, BOUNDARY_SPECIMEN], T_GRANT,
    )
    archive.add_grant(
        GRANT_B, "TRUSTEE-REVIEWER-B", WINDOW_B,
        [ALPHA_SPECIMEN], T_GRANT,
    )

    # --- first formal release ----------------------------------------------
    v1 = archive.publish_version(
        "PUBLIC-COST-V1", T_V1,
        change_scope={
            "kind": "INITIAL_RELEASE",
            "included_new": [ALPHA_SPECIMEN],
            "excluded_pending": [BOUNDARY_SPECIMEN],
            "note": "Boundary 仅持有条件贡献且线路未公开，材料不足，挂起而非丢弃。",
        },
        retained_totals_note="首个版本，无历史保留总计。",
    )
    v1_synthetic = archive.donate_synthetic(ALPHA_SPECIMEN, T_V1)

    # --- withdrawal of the conditional contribution ------------------------
    archive.withdraw_contribution(
        BOUNDARY_SPECIMEN, T_WITHDRAW,
        "隔壁教研台撤出有条件贡献；未满足条件即失效，逐个失效，不影响 Alpha 标本。",
    )

    # --- corrected fee on the old round, then arrival revalidation ---------
    archive.restore_specimen(
        BOUNDARY_REVISION, corrected_batch,
        at=T_CORRECT, replaced_specimen_id=BOUNDARY_SPECIMEN,
        consent=ConsentStatus.CONTRIBUTED, line_public=True,
    )

    # --- revoke exactly one authorization usage scope ----------------------
    # The revision inherits the comparison access previously attached to the
    # invalidated specimen, and that single scope is then revoked.
    archive.transfer_grant_scope(
        GRANT_A, BOUNDARY_SPECIMEN, BOUNDARY_REVISION, T_REVOKE,
        "Boundary 修订件恢复来样，受托对照访问从失效旧件接续到修订件。",
    )
    archive.revoke_grant_scope(
        GRANT_A, BOUNDARY_REVISION, T_REVOKE,
        "恢复来样后只撤一份授权使用范围：受托人 A 对 Boundary 修订件的对照访问；"
        "其 Alpha 访问和受托人 B 不受影响。",
    )
    # The second resource window closes, leaving one independent review window.
    archive.close_window(WINDOW_B, T_REVOKE, "独立审阅资源窗 B 到期关闭，只剩 A 一个资源窗。")

    # --- second formal release ---------------------------------------------
    v2 = archive.publish_version(
        "PUBLIC-COST-V2", T_V2,
        change_scope={
            "kind": "REVISION_AND_SCOPE_CHANGE",
            "added": [BOUNDARY_REVISION],
            "invalidated": [BOUNDARY_SPECIMEN],
            "fee_correction": {
                "specimen": BOUNDARY_REVISION,
                "old_fee": str(boundary_batch.fees_total),
                "corrected_fee": str(corrected_fee),
                "old_content_sha256": boundary_specimen.content_sha256,
                "new_content_sha256": archive.specimens[BOUNDARY_REVISION].content_sha256,
                "note": "旧轮实际费用被更正；旧标本不回写，以修订件进入新版本。",
            },
            "grant_scope_revoked": {"grant": GRANT_A, "specimen": BOUNDARY_REVISION},
            "grant_scope_transferred": {
                "grant": GRANT_A, "from": BOUNDARY_SPECIMEN, "to": BOUNDARY_REVISION,
            },
            "window_closed": WINDOW_B,
        },
        retained_totals_note=(
            "v1 已固化的 Alpha 总计原样保留；v2 在其上加入 Boundary 修订件，"
            "已发版本清单哈希不回写。"
        ),
    )
    v2_synthetic = archive.donate_synthetic(BOUNDARY_REVISION, T_V2)

    return {
        "archive": archive,
        "alpha_batch": alpha_batch,
        "boundary_batch": boundary_batch,
        "corrected_boundary_batch": corrected_batch,
        "corrected_fee": corrected_fee,
        "v1": v1,
        "v2": v2,
        "v1_synthetic": v1_synthetic,
        "v2_synthetic": v2_synthetic,
        "title_answer": _title_answer(archive, v1, v2),
    }


def _title_answer(archive: CostArchive, v1: Any, v2: Any) -> dict[str, Any]:
    alpha = archive.specimens[ALPHA_SPECIMEN]
    boundary_v1 = archive.specimens[BOUNDARY_SPECIMEN]
    boundary_v2 = archive.specimens[BOUNDARY_REVISION]
    v1_excluded = {item["specimen_id"]: item for item in v1.excluded}
    boundary_v1_pending = v1_excluded.get(BOUNDARY_SPECIMEN, {})
    return {
        "question": "两个研究账号都只花了一笔费用，哪份成果能进入公开成本档？",
        "alpha": {
            "portfolio_id": "P-TEACH-ALPHA",
            "specimen_id": ALPHA_SPECIMEN,
            "in_v1": ALPHA_SPECIMEN in v1.included_specimen_ids,
            "in_v2": ALPHA_SPECIMEN in v2.included_specimen_ids,
            "reason": "贡献有效且风险线路公开，v1 即可进入并保留到 v2。",
            "total_execution_cost": alpha.batch["total_execution_cost"],
        },
        "boundary": {
            "portfolio_id": "P-BOUNDARY-JITTER",
            "v1_specimen": BOUNDARY_SPECIMEN,
            "v1_state": boundary_v1_pending.get("state", boundary_v1.state.value),
            "v1_pending_reason": boundary_v1_pending.get("reason", boundary_v1.pending_reason),
            "later_state": boundary_v1.state.value,
            "v2_specimen": BOUNDARY_REVISION,
            "v2_state": boundary_v2.state.value,
            "reason": (
                "v1 时只有条件贡献且线路不公开，挂起、不能入档；条件贡献随后撤出，"
                "旧件失效；费用更正后的修订件以有效贡献、公开线路恢复，才进入 v2。"
            ),
        },
        "conclusion": (
            "首轮发布只有 Alpha（P-TEACH-ALPHA）的成果能进入公开成本档；"
            "Boundary（P-BOUNDARY-JITTER）到 v2 完成更正、恢复并重新授权后才入档。"
        ),
    }


def write_archive_artifacts(out_dir: str | Path = "reports/public_archive") -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    result = run_archive_lifecycle()
    archive = result["archive"]

    export = archive.export()
    write_json(out / "public_cost_archive.json", export)
    write_json(out / "manifest_v1.json", result["v1"].as_dict())
    write_json(out / "manifest_v2.json", result["v2"].as_dict())
    write_json(
        out / "cost_batches.json",
        {
            "alpha_real_batch": result["alpha_batch"].as_dict(),
            "boundary_real_batch": result["boundary_batch"].as_dict(),
            "boundary_corrected_batch": result["corrected_boundary_batch"].as_dict(),
        },
    )
    write_json(out / "title_answer.json", result["title_answer"])

    from .frozen_package import freeze_manifest, write_frozen_package

    freeze_v1 = freeze_manifest(
        result["v1"], archive.specimens,
        package_id="FREEZE-V1-001",
        change_note="路线 A 对照：稳住 v1 已承诺的 Alpha 聚合范围；变化只通过新包+变更说明发布。",
    )
    freeze_v2 = freeze_manifest(
        result["v2"], archive.specimens,
        package_id="FREEZE-V2-001",
        change_note="路线 A 对照：新冻结包，变更说明记录 Boundary 修订件与单份授权撤权。",
    )
    write_frozen_package(out / "frozen_package_v1.json", freeze_v1)
    write_frozen_package(out / "frozen_package_v2.json", freeze_v2)
    result["frozen_v1"] = freeze_v1
    result["frozen_v2"] = freeze_v2

    from .archive_reporting import render_archive_markdown

    (out / "PUBLIC_COST_ARCHIVE.md").write_text(
        render_archive_markdown(result), encoding="utf-8"
    )
    return result
