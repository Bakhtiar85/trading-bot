from datetime import datetime, timezone

from bot.guard import DailyGuard

DAY = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)  # 10:00 NY, trading day 12-01 18:00


def test_allows_normal_trade():
    g = DailyGuard()
    assert g.can_open(DAY, 500, 500, 0).allowed


def test_blocks_when_trade_open():
    d = DailyGuard().can_open(DAY, 500, 500, 1)
    assert not d.allowed and "already open" in d.reason


def test_blocks_in_no_trade_window():
    t = datetime(2026, 12, 2, 22, 0, tzinfo=timezone.utc)  # 17:00 NY
    assert not DailyGuard().can_open(t, 500, 500, 0).allowed


def test_max_ten_trades():
    g = DailyGuard()
    for _ in range(10):
        assert g.can_open(DAY, 500, 500, 0).allowed
        g.record_open()
    d = g.can_open(DAY, 500, 500, 0)
    assert not d.allowed and "max trades" in d.reason


def test_daily_loss_limit_halts_until_next_day():
    g = DailyGuard()
    g.can_open(DAY, 500, 500, 0)  # day starts at balance 500
    assert not g.must_close_all(DAY, 500, 451)  # 9.8% down
    assert g.must_close_all(DAY, 500, 450)  # exactly 10% down
    assert not g.can_open(DAY, 500, 500, 0).allowed  # stays halted even if equity recovers
    # next trading day starts 18:00 NY = 23:00 UTC
    nxt = datetime(2026, 12, 2, 23, 5, tzinfo=timezone.utc)
    d = g.can_open(nxt, 450, 450, 0)
    assert d.allowed and g.state.start_balance == 450 and g.state.trades_today == 0


def test_persistence_roundtrip(tmp_path):
    g = DailyGuard()
    g.can_open(DAY, 500, 500, 0)
    g.record_open()
    f = tmp_path / "state.json"
    g.save(f)
    g2 = DailyGuard.load(f)
    assert g2.state == g.state
    assert DailyGuard.load(tmp_path / "missing.json").state.trades_today == 0


def test_capital_survives_day_rollover_and_persistence(tmp_path):
    g = DailyGuard()
    g.state.capital = 500.0
    g.can_open(DAY, 500, 500, 0)
    assert g.state.capital == 500.0
    nxt = datetime(2026, 12, 2, 23, 5, tzinfo=timezone.utc)
    g.can_open(nxt, 500, 500, 0)  # new trading day
    assert g.state.capital == 500.0
    g.save(tmp_path / "s.json")
    assert DailyGuard.load(tmp_path / "s.json").state.capital == 500.0
