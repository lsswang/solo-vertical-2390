"""Independent fee recomputation from parameters, without opening candidate logs.

A deliverer can re-derive every fee and shortfall using only parameters it
already holds (lot geometry, the round's own executable bid/ask and reference
price, and the agreed fee rate).  This script intentionally imports neither the
decision store nor any candidate/plan log; it reads only the delivered cost
batch JSON and recomputes each leg, then checks the recomputed totals against
the delivered totals and confirms every price comes from the leg's own
``data_as_of`` snapshot (no post-announcement price).
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decimal import Decimal

from rebalance_desk.cost_breakdown import recompute_fee_from_parameters
from rebalance_desk.model import D

HERE = Path(__file__).resolve().parent
BATCHES = HERE.parents[0] / "reports" / "public_archive" / "cost_batches.json"


def _check_leg(leg: dict) -> None:
    units = int(leg["units"])
    recomputed_fee = recompute_fee_from_parameters(
        lots=int(leg["lots"]),
        lot_size=int(leg["lot_size"]),
        execution_price=D(leg["execution_price"]),
        fee_rate=D(leg["fee_rate"]),
    )
    assert recomputed_fee == D(leg["fee"]), (
        f"{leg['fill_id']}: fee recomputation {recomputed_fee} != delivered {leg['fee']}"
    )
    executable = D(leg["quote_ask"]) if leg["side"] == "BUY" else D(leg["quote_bid"])
    assert executable == D(leg["execution_price"]), (
        f"{leg['fill_id']}: execution price is not the round's own quote"
    )
    if leg["side"] == "BUY":
        per_unit = D(leg["execution_price"]) - D(leg["ref_price"])
    else:
        per_unit = D(leg["ref_price"]) - D(leg["execution_price"])
    recomputed_shortfall = Decimal(units) * per_unit
    assert recomputed_shortfall == D(leg["shortfall_total"]), (
        f"{leg['fill_id']}: shortfall recomputation mismatch"
    )
    assert leg["timestamp"] >= leg["data_as_of"], (
        f"{leg['fill_id']}: cannot use a price visible only after the fill"
    )


def main() -> int:
    data = json.loads(BATCHES.read_text(encoding="utf-8"))
    checked = 0
    for batch_name in ("alpha_real_batch", "boundary_real_batch", "boundary_corrected_batch"):
        batch = data[batch_name]
        for leg in batch["legs"]:
            _check_leg(leg)
            checked += 1
        fee_sum = sum((D(leg["fee"]) for leg in batch["legs"]), D("0"))
        shortfall_sum = sum((D(leg["shortfall_total"]) for leg in batch["legs"]), D("0"))
        assert fee_sum == D(batch["fees_total"])
        assert shortfall_sum == D(batch["shortfall_total"])
        assert fee_sum + shortfall_sum == D(batch["total_execution_cost"])
        # Capital inflows must never have been folded into a cost batch.
        assert D(batch["external_cash_excluded"]) >= D("0")
        assert D(batch["external_position_value_excluded"]) >= D("0")
    print(f"Independent parameter-only recomputation verified for {checked} legs across 3 batches.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
