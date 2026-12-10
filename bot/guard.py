"""Daily trading guard: one open trade, 10 trades/day, 10% daily loss limit,
no trading 16:00-18:00 NY. The trading day starts 18:00 NY.

State can be saved/restored so a restart mid-day does not reset the counters.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict, field
from datetime import datetime
from pathlib import Path

from .config import Config, DEFAULT
from .sessions import in_no_trade_window, trading_day_key, weekend_flatten_due


@dataclass
class GuardState:
    day_key: str = ""
    start_balance: float = 0.0
    trades_today: int = 0
    halted: bool = False  # daily loss limit hit: wait for next trading day
    used_setups: list = field(default_factory=list)  # setup keys already traded today
    capital: float = 0.0  # initial_capital these counters belong to; a change resets them


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""


class DailyGuard:
    def __init__(self, cfg: Config = DEFAULT, state: GuardState | None = None):
        self.cfg = cfg
        self.state = state or GuardState()

    # -- day rollover ------------------------------------------------------
    def roll(self, now: datetime, balance: float) -> None:
        """Reset counters when a new trading day (18:00 NY) begins."""
        key = trading_day_key(now, self.cfg)
        if key != self.state.day_key:
            self.state = GuardState(day_key=key, start_balance=balance, capital=self.state.capital)

    # -- queries -----------------------------------------------------------
    def loss_limit_hit(self, equity: float) -> bool:
        s = self.state
        if s.start_balance <= 0:
            return False
        loss = s.start_balance - equity
        return loss >= s.start_balance * self.cfg.daily_loss_limit_pct / 100.0

    def must_close_all(self, now: datetime, balance: float, equity: float) -> bool:
        """True when the daily loss limit is reached: close everything, halt."""
        self.roll(now, balance)
        if self.loss_limit_hit(equity):
            self.state.halted = True
        return self.state.halted

    def can_open(self, now: datetime, balance: float, equity: float, open_positions: int) -> Decision:
        self.roll(now, balance)
        if self.must_close_all(now, balance, equity):
            return Decision(False, "daily loss limit reached")
        if weekend_flatten_due(now, self.cfg):
            return Decision(False, "weekend: gold market closed (Fri 17:00 - Sun 18:00 NY)")
        if in_no_trade_window(now, self.cfg):
            return Decision(False, "no-trade window 16:00-18:00 NY")
        if open_positions >= self.cfg.max_open_trades:
            return Decision(False, "a trade is already open")
        if self.state.trades_today >= self.cfg.max_trades_per_day:
            return Decision(False, "max trades per day reached")
        return Decision(True)

    def is_used(self, setup_key: str) -> bool:
        return setup_key in self.state.used_setups

    def record_open(self, setup_key: str | None = None) -> None:
        self.state.trades_today += 1
        if setup_key:
            self.state.used_setups.append(setup_key)

    # -- persistence -------------------------------------------------------
    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(asdict(self.state)), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path, cfg: Config = DEFAULT) -> "DailyGuard":
        p = Path(path)
        if not p.exists():
            return cls(cfg)
        return cls(cfg, GuardState(**json.loads(p.read_text(encoding="utf-8"))))
