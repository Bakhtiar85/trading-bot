"""Money management: take profit, stop loss and lot size.

Rules from LOGIC.docx:
  * Take profit = 5% or 10% of the current balance (in account currency).
  * Stop loss   = TP / RR, with RR 1:2 or 1:3.
  * Lot is fixed at 0.01 up to $250; above that only a human can change it,
    and the bot stays at 0.01 until they do.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .config import Config, DEFAULT


class Direction(str, Enum):
    BUY = "buy"
    SELL = "sell"


def tp_amount(balance: float, tp_pct: float) -> float:
    """Profit target in account currency: balance * pct / 100."""
    return balance * tp_pct / 100.0


def sl_amount(tp: float, rr: float) -> float:
    """Loss limit in account currency: TP / RR (RR 2 -> half, RR 3 -> third)."""
    if rr <= 0:
        raise ValueError("rr must be positive")
    return tp / rr


def lot_size(balance: float, human_override: float | None = None, cfg: Config = DEFAULT) -> float:
    """Lot size per the document's two conditions."""
    if balance <= cfg.fixed_lot_max_balance:
        return cfg.fixed_lot  # fixed, nobody changes it
    if human_override is not None and human_override > 0:
        return human_override
    return cfg.fixed_lot


def price_distance(amount: float, lot: float, cfg: Config = DEFAULT) -> float:
    """Price move that produces `amount` of P/L for `lot` lots."""
    return amount / (lot * cfg.contract_size)


@dataclass(frozen=True)
class TradePlan:
    direction: Direction
    entry: float
    sl: float
    tp: float
    lot: float
    tp_amount: float
    sl_amount: float
    rr: float
    tp_pct: float


def build_plan(
    direction: Direction,
    entry: float,
    balance: float,
    rr: float,
    tp_pct: float | None = None,
    human_lot: float | None = None,
    cfg: Config = DEFAULT,
) -> TradePlan:
    """Dollar-based levels, exactly as the document's tables define them."""
    if rr not in cfg.rr_options:
        raise ValueError(f"rr must be one of {cfg.rr_options}")
    pct = cfg.default_tp_pct if tp_pct is None else tp_pct
    if pct not in cfg.tp_pct_options:
        raise ValueError(f"tp_pct must be one of {cfg.tp_pct_options}")

    lot = lot_size(balance, human_lot, cfg)
    tp_amt = tp_amount(balance, pct)
    sl_amt = sl_amount(tp_amt, rr)
    tp_dist = price_distance(tp_amt, lot, cfg)
    sl_dist = price_distance(sl_amt, lot, cfg)
    sign = 1 if direction is Direction.BUY else -1
    return TradePlan(
        direction=direction,
        entry=entry,
        sl=entry - sign * sl_dist,
        tp=entry + sign * tp_dist,
        lot=lot,
        tp_amount=tp_amt,
        sl_amount=sl_amt,
        rr=rr,
        tp_pct=pct,
    )


def choose_rr(
    direction: Direction,
    entry: float,
    invalidation: float,
    balance: float,
    tp_pct: float | None = None,
    human_lot: float | None = None,
    cfg: Config = DEFAULT,
) -> TradePlan | None:
    """Pick 1:3 or 1:2 from the setup (ASSUMPTION: the doc says RR "depends on setup").

    The stop must sit at or beyond the structural invalidation level (the sweep
    extreme / MSS swing), otherwise ordinary noise would stop the trade out.
    Try the best RR first, for the smaller TP% first (5%, then 10% when no TP%
    is given). If no combination gives a wide enough stop, there is no proper
    RR, so return None ("don't trade and wait for next time").
    """
    wrong_side = invalidation >= entry if direction is Direction.BUY else invalidation <= entry
    if wrong_side:
        return None
    needed = abs(entry - invalidation)
    # ASSUMPTION: with no TP% given, try the smaller target first (5%), then 10%.
    pcts = (tp_pct,) if tp_pct is not None else tuple(sorted(cfg.tp_pct_options))
    for pct in pcts:
        for rr in sorted(cfg.rr_options, reverse=True):
            plan = build_plan(direction, entry, balance, rr, pct, human_lot, cfg)
            if abs(entry - plan.sl) >= needed and fee_share_ok(plan, cfg):
                return plan
    return None


def round_trip_fee(entry: float, lot: float, cfg: Config = DEFAULT) -> float:
    """Estimated fee for opening and closing with market orders, in account currency."""
    return entry * lot * cfg.contract_size * 2 * cfg.taker_fee_pct / 100.0


def fee_share_ok(plan: TradePlan, cfg: Config = DEFAULT) -> bool:
    """Fees must stay a small part of the planned loss, or small stops just bleed away."""
    if cfg.max_fee_share_pct <= 0:
        return True
    return round_trip_fee(plan.entry, plan.lot, cfg) <= plan.sl_amount * cfg.max_fee_share_pct / 100.0
