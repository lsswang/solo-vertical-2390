"""Auditable decomposition of real execution cost.

Every cost specimen is built from one real paper fill plus the quote snapshot
that was actually available on that round (its ``data_as_of`` is the knowledge
time).  A fill's execution price must equal the bid for a sell or the ask for a
buy recorded in the same snapshot; later-round quotes are never consulted, so
the decomposition cannot use a price only visible after the fill.

The cost is split into:

* explicit fee charged by the paper desk, and
* bid/ask shortfall: the difference between the executable quote and the
  reference price of the same snapshot.

External cash contributions and in-kind position injections are *not*
execution cost: they are recorded in the ledger as ``EXTERNAL_CASH`` /
``EXTERNAL_POSITION`` events and are deliberately excluded here.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping

from .model import D, Side, Snapshot

ZERO = D("0")


class CostSourceError(ValueError):
    """Raised when a fill cannot be tied to a quote known at its own round."""


@dataclass(frozen=True)
class LegCost:
    """Cost of one executed leg, traceable to one snapshot quote."""

    fill_id: str
    portfolio_id: str
    snapshot_id: str
    leg_id: str
    timestamp: str
    data_as_of: str
    visible_through: str
    instrument_id: str
    side: str
    lots: int
    lot_size: int
    units: int
    quote_bid: Decimal
    quote_ask: Decimal
    ref_price: Decimal
    execution_price: Decimal
    gross: Decimal
    fee_rate: Decimal
    fee: Decimal
    shortfall_per_unit: Decimal
    shortfall_total: Decimal
    total_cost: Decimal

    def as_dict(self) -> dict[str, Any]:
        return {key: (str(value) if isinstance(value, Decimal) else value)
                for key, value in self.__dict__.items()}


@dataclass(frozen=True)
class BatchCost:
    """All legs of one research account, i.e. its single fee batch."""

    portfolio_id: str
    session_id: str
    leg_count: int
    gross_notional: Decimal
    fees_total: Decimal
    shortfall_total: Decimal
    total_execution_cost: Decimal
    legs: tuple[LegCost, ...]
    external_cash_excluded: Decimal
    external_position_value_excluded: Decimal
    exclusion_note: str

    def as_dict(self) -> dict[str, Any]:
        data = {
            key: (str(value) if isinstance(value, Decimal) else value)
            for key, value in self.__dict__.items()
            if key != "legs"
        }
        data["legs"] = [leg.as_dict() for leg in self.legs]
        return data


def _quantize_fee(value: Decimal, rounding: int = 2) -> Decimal:
    return value.quantize(Decimal(10) ** (-rounding), rounding=ROUND_HALF_UP)


def recompute_fee_from_parameters(
    *,
    lots: int,
    lot_size: int,
    execution_price: Decimal | str,
    fee_rate: Decimal | str,
    rounding: int = 2,
) -> Decimal:
    """Recompute one fee using only parameters the counterparty already holds.

    This never reads a fill, a decision or a candidate log: the caller supplies
    the round's own executable price, the lot geometry and the agreed rate.
    """
    gross = Decimal(lots * lot_size) * D(execution_price)
    return _quantize_fee(gross * D(fee_rate), rounding)


def decompose_leg_cost(
    fill: Any,
    snapshot: Snapshot,
    *,
    fee_rate: Decimal | str | None = None,
) -> LegCost:
    """Decompose one fill into fee and shortfall, anchored on its own snapshot.

    ``fill`` may be a :class:`~rebalance_desk.model.Fill` or its ``as_dict()``
    mapping (e.g. a row read back from ``fills.jsonl``).  The snapshot must be
    the append-only snapshot recorded for the same round; its quote is the only
    price evidence allowed.
    """
    data = fill.as_dict() if hasattr(fill, "as_dict") else dict(fill)
    fill_id = data["fill_id"]
    snapshot_id = data["snapshot_id"]
    if snapshot.snapshot_id != snapshot_id:
        raise CostSourceError(
            f"fill {fill_id} cites {snapshot_id} but was matched to "
            f"snapshot {snapshot.snapshot_id}"
        )
    instrument_id = data["instrument_id"]
    if instrument_id not in snapshot.quotes:
        raise CostSourceError(
            f"fill {fill_id}: instrument {instrument_id} has no quote in "
            f"snapshot {snapshot_id}"
        )
    quote = snapshot.quotes[instrument_id]
    side = Side(data["side"])
    expected_price = quote.ask if side == Side.BUY else quote.bid
    execution_price = D(data["execution_price"])
    if execution_price != expected_price:
        raise CostSourceError(
            f"fill {fill_id} executed at {execution_price} but the quote known "
            f"at {snapshot.data_as_of.isoformat()} priced {side.value} at "
            f"{expected_price}; a later/foreign price is not admissible"
        )
    if D(data["ref_price"]) != quote.ref_price:
        raise CostSourceError(
            f"fill {fill_id} reference price {data['ref_price']} does not match "
            f"the {snapshot_id} snapshot reference {quote.ref_price}"
        )

    units = int(data["units"])
    lots = int(data["lots"])
    lot_size = int(data["lot_size"])
    gross = D(data["gross"])
    rate = D(fee_rate) if fee_rate is not None else D(data.get("fee_rate", "0.0002"))
    recorded_fee = D(data["fee"])
    recomputed_fee = recompute_fee_from_parameters(
        lots=lots,
        lot_size=lot_size,
        execution_price=execution_price,
        fee_rate=rate,
    )
    if recomputed_fee != recorded_fee:
        raise CostSourceError(
            f"fill {fill_id}: recorded fee {recorded_fee} disagrees with the "
            f"parameter-only recomputation {recomputed_fee}"
        )

    if side == Side.BUY:
        shortfall_per_unit = execution_price - quote.ref_price
    else:
        shortfall_per_unit = quote.ref_price - execution_price
    shortfall_total = Decimal(units) * shortfall_per_unit
    total_cost = recorded_fee + shortfall_total

    return LegCost(
        fill_id=fill_id,
        portfolio_id=data["portfolio_id"],
        snapshot_id=snapshot_id,
        leg_id=data["leg_id"],
        timestamp=data["timestamp"],
        data_as_of=snapshot.data_as_of.isoformat(),
        visible_through=snapshot.visible_through.isoformat(),
        instrument_id=instrument_id,
        side=side.value,
        lots=lots,
        lot_size=lot_size,
        units=units,
        quote_bid=quote.bid,
        quote_ask=quote.ask,
        ref_price=quote.ref_price,
        execution_price=execution_price,
        gross=gross,
        fee_rate=D(rate),
        fee=recorded_fee,
        shortfall_per_unit=shortfall_per_unit,
        shortfall_total=shortfall_total,
        total_cost=total_cost,
    )


def decompose_batch(
    fills: list[Any],
    snapshots_by_id: Mapping[str, Snapshot],
    *,
    ledger_events: list[Any] | None = None,
    fee_rates: Mapping[str, Decimal | str] | None = None,
) -> BatchCost:
    """Decompose every real fill of one account into its single cost batch."""
    if not fills:
        raise CostSourceError("a cost batch needs at least one real fill")
    legs: list[LegCost] = []
    session_ids = set()
    portfolio_ids = set()
    for fill in fills:
        data = fill.as_dict() if hasattr(fill, "as_dict") else fill
        snapshot = snapshots_by_id[data["snapshot_id"]]
        rate = (fee_rates or {}).get(data["instrument_id"], "0.0002")
        legs.append(decompose_leg_cost(fill, snapshot, fee_rate=rate))
        session_ids.add(data["session_id"])
        portfolio_ids.add(data["portfolio_id"])
    if len(portfolio_ids) != 1:
        raise CostSourceError(f"one batch must belong to one account, got {portfolio_ids}")

    external_cash = ZERO
    external_position_value = ZERO
    for event in ledger_events or []:
        event_data = event.as_dict() if hasattr(event, "as_dict") else event
        kind = event_data["kind"]
        if kind == "EXTERNAL_CASH":
            external_cash += D(event_data["cash_delta"])
        elif kind == "EXTERNAL_POSITION":
            external_position_value += Decimal(int(event_data["units_delta"])) * D(
                event_data["price"]
            )

    fees_total = sum((leg.fee for leg in legs), ZERO)
    shortfall_total = sum((leg.shortfall_total for leg in legs), ZERO)
    gross_total = sum((leg.gross for leg in legs), ZERO)
    return BatchCost(
        portfolio_id=next(iter(portfolio_ids)),
        session_id=sorted(session_ids)[0],
        leg_count=len(legs),
        gross_notional=gross_total,
        fees_total=fees_total,
        shortfall_total=shortfall_total,
        total_execution_cost=fees_total + shortfall_total,
        legs=tuple(legs),
        external_cash_excluded=external_cash,
        external_position_value_excluded=external_position_value,
        exclusion_note=(
            "EXTERNAL_CASH and EXTERNAL_POSITION ledger events are capital "
            "inflows, never fees; they are excluded from execution cost."
        ),
    )


def verify_recomputation_without_logs(leg: LegCost) -> dict[str, Decimal]:
    """Independent recomputation from parameters, with no candidate-log access.

    Given a delivered :class:`LegCost`, recompute the fee and the shortfall
    purely from the round's own quote parameters and lot geometry.  The input
    carries no decision or candidate-log fields, and this function opens no
    log file.
    """
    recomputed_fee = recompute_fee_from_parameters(
        lots=leg.lots,
        lot_size=leg.lot_size,
        execution_price=leg.execution_price,
        fee_rate=leg.fee_rate,
    )
    if recomputed_fee != leg.fee:
        raise CostSourceError(
            f"{leg.fill_id}: independent fee recomputation {recomputed_fee} "
            f"!= delivered fee {leg.fee}"
        )
    executable = leg.quote_ask if leg.side == Side.BUY.value else leg.quote_bid
    if executable != leg.execution_price:
        raise CostSourceError(
            f"{leg.fill_id}: execution price {leg.execution_price} is not the "
            f"round's own {leg.side} quote {executable}"
        )
    per_unit = (
        leg.execution_price - leg.ref_price
        if leg.side == Side.BUY.value
        else leg.ref_price - leg.execution_price
    )
    recomputed_shortfall = Decimal(leg.units) * per_unit
    if recomputed_shortfall != leg.shortfall_total:
        raise CostSourceError(
            f"{leg.fill_id}: independent shortfall {recomputed_shortfall} "
            f"!= delivered {leg.shortfall_total}"
        )
    return {
        "recomputed_fee": recomputed_fee,
        "recomputed_shortfall": recomputed_shortfall,
        "recomputed_total": recomputed_fee + recomputed_shortfall,
    }
