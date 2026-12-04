from datetime import timezone, datetime

from bot.engine import commit, decide
from bot.guard import DailyGuard
from bot.risk import Direction, choose_rr
from bot.strategies import MarketData

from test_strategies import s2_data


def test_decide_returns_plan_with_levels():
    d = decide(s2_data(True), balance=500, equity=500, open_positions=0, guard=DailyGuard())
    assert d.trade and d.plan.direction is Direction.SELL
    assert d.plan.sl > d.plan.entry > d.plan.tp  # sell: stop above, target below
    assert d.plan.rr == 3 and d.plan.lot == 0.01 and d.signal.strategy == "S2"


def test_same_setup_is_traded_once():
    g = DailyGuard()
    data = s2_data(True)
    first = decide(data, 500, 500, 0, g)
    commit(g, first)
    again = decide(data, 500, 500, 0, g)
    assert not again.trade and again.reason == "S2 already traded"
    assert g.state.trades_today == 1


def test_blocked_while_a_trade_is_open():
    d = decide(s2_data(True), 500, 500, open_positions=1, guard=DailyGuard())
    assert not d.trade and "already open" in d.reason


def test_blocked_after_daily_loss_limit():
    g = DailyGuard()
    data = s2_data(True)
    g.can_open(data.now, 500, 500, 0)
    d = decide(data, 500, 440, 0, g)
    assert not d.trade and "daily loss" in d.reason


def test_no_setup_reason():
    data = MarketData(s2_data(True).now, 100.0, {})
    d = decide(data, 500, 500, 0, DailyGuard())
    assert not d.trade and d.reason == "no setup"


def test_rr_falls_back_to_1_to_2_then_skips():
    # $500 @5%: TP $25 -> SL $8.33 (1:3) or $12.50 (1:2); 0.01 lot gold: $1 = 1 point
    p3 = choose_rr(Direction.BUY, 2000, 1992, 500, tp_pct=5)      # needs 8 <= 8.33
    p2 = choose_rr(Direction.BUY, 2000, 1989, 500, tp_pct=5)      # needs 11: 1:3 too tight, 1:2 ok
    none = choose_rr(Direction.BUY, 2000, 1985, 500, tp_pct=5)    # needs 15 > 12.5: no proper RR
    assert p3.rr == 3 and p2.rr == 2 and none is None
    assert choose_rr(Direction.BUY, 2000, 2001, 500) is None      # invalidation on the wrong side


def test_auto_tp_moves_to_10_percent_when_5_does_not_fit():
    small = choose_rr(Direction.BUY, 2000, 1992, 500)    # fits at 5%
    wide = choose_rr(Direction.BUY, 2000, 1985, 500)     # 5% max SL 12.5 < 15; 10% 1:3 gives 16.67
    assert small.tp_pct == 5 and wide.tp_pct == 10 and wide.rr == 3
    assert choose_rr(Direction.BUY, 2000, 1978, 500).rr == 2  # needs 22: only 10% at 1:2 (SL 25) fits
    assert choose_rr(Direction.BUY, 2000, 1970, 500) is None  # even 10% 1:2 (SL 25) is too tight
