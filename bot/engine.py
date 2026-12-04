"""Decision engine: guard -> strategies -> risk plan.

`decide` is pure with respect to the broker: it looks at the market snapshot and
account numbers and says what to do. The caller sends the order and then calls
`commit` so the guard counts the trade and never re-trades the same setup.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import Config, DEFAULT
from .guard import DailyGuard
from .risk import TradePlan, choose_rr
from .strategies import ALL, MarketData, Signal


@dataclass(frozen=True)
class Decision:
    plan: TradePlan | None = None
    signal: Signal | None = None
    reason: str = ""  # why there is no trade (or a short note on the trade)

    @property
    def trade(self) -> bool:
        return self.plan is not None


def decide(
    data: MarketData,
    balance: float,
    equity: float,
    open_positions: int,
    guard: DailyGuard,
    tp_pct: float | None = None,
    human_lot: float | None = None,
    cfg: Config = DEFAULT,
) -> Decision:
    gate = guard.can_open(data.now, balance, equity, open_positions)
    if not gate.allowed:
        return Decision(reason=gate.reason)

    skipped = []
    for strat in ALL:
        sig = strat.evaluate(data, cfg)
        if sig is None:
            continue
        if guard.is_used(sig.key):
            skipped.append(f"{sig.strategy} already traded")
            continue
        plan = choose_rr(sig.direction, sig.entry, sig.invalidation, balance, tp_pct, human_lot, cfg)
        if plan is None:
            skipped.append(f"{sig.strategy} no proper RR")
            continue
        return Decision(plan=plan, signal=sig, reason=sig.reason)
    return Decision(reason="; ".join(skipped) or "no setup")


def commit(guard: DailyGuard, decision: Decision) -> None:
    """Call after the order was actually placed."""
    if decision.signal is not None:
        guard.record_open(decision.signal.key)
