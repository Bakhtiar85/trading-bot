from datetime import datetime, timezone

from bot.journal import Journal, summarize
from bot.runner import settle_closed_trade


def open_rec(tid="S3:buy:1", **kw):
    return dict(id=tid, strategy="S3", direction="buy", reason="r", entry=100.0, sl=90.0, tp=120.0,
                rr=2, tp_pct=5, lot=0.01, dry_run=False, **kw)


def test_status_roundtrip_and_atomic(tmp_path):
    j = Journal(tmp_path)
    assert j.read_status() is None
    j.write_status({"price": 1.5})
    st = j.read_status()
    assert st["price"] == 1.5 and "updated" in st and st["pid"] > 0
    assert not (tmp_path / "status.json.tmp").exists()


def test_open_close_merge_and_unclosed(tmp_path):
    j = Journal(tmp_path)
    j.record_open(open_rec())
    assert j.unclosed()["id"] == "S3:buy:1"
    j.record_close("S3:buy:1", exit=120.0, pnl=19.5, outcome="take profit")
    t = j.trades()[0]
    assert t["pnl"] == 19.5 and t["outcome"] == "take profit" and t["exit"] == 120.0
    assert j.unclosed() is None


def test_dry_run_trades_are_never_unclosed(tmp_path):
    j = Journal(tmp_path)
    j.record_open({**open_rec(), "dry_run": True})
    assert j.unclosed() is None


def test_reader_survives_half_written_line(tmp_path):
    j = Journal(tmp_path)
    j.record_event("skipped", "S3 no proper RR")
    with open(tmp_path / "events.jsonl", "a", encoding="utf-8") as f:
        f.write('{"time": "broken')
    assert len(j.events()) == 1


def test_events_newest_first(tmp_path):
    j = Journal(tmp_path)
    j.record_event("skipped", "first")
    j.record_event("error", "second")
    assert [e["message"] for e in j.events()] == ["second", "first"]


def test_baseline_is_kept_across_restarts(tmp_path):
    assert Journal(tmp_path).baseline(5000.0) == 5000.0
    assert Journal(tmp_path).baseline(7777.0) == 5000.0


def test_summary_numbers():
    now = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)  # trading day began 12-01 23:00 UTC
    trades = [
        {"strategy": "S1", "rr": 2, "pnl": 10.0, "closed_at": "2026-12-02T10:00:00+00:00"},
        {"strategy": "S2", "rr": 3, "pnl": -4.0, "closed_at": "2026-12-02T12:00:00+00:00"},
        {"strategy": "S2", "rr": 3, "pnl": 6.0, "closed_at": "2026-11-30T12:00:00+00:00"},  # an earlier day
        {"strategy": "S3", "rr": 2, "pnl": None},  # still open
    ]
    s = summarize(trades, now=now)
    assert s["trades_total"] == 4 and s["trades_closed"] == 3
    assert s["wins"] == 2 and s["losses"] == 1 and s["win_rate"] == 66.7
    assert s["total_pnl"] == 12.0 and s["today_pnl"] == 6.0
    assert s["by_strategy"]["S2"] == {"trades": 2, "wins": 1, "pnl": 2.0}
    assert [p["pnl"] for p in s["equity_curve"]] == [10.0, 6.0, 12.0]
    assert summarize([])["win_rate"] is None


class FakeEx:
    def __init__(self, fills):
        self.fills, self.cancelled = fills, False

    def fills_since(self, symbol, start_ms):
        return self.fills

    def cancel_conditionals(self, symbol):
        self.cancelled = True


def test_settle_take_profit(tmp_path):
    j = Journal(tmp_path)
    j.record_open(open_rec())
    ex = FakeEx([
        {"side": "BUY", "price": "100", "qty": "1", "realizedPnl": "0", "commission": "0.05"},
        {"side": "SELL", "price": "120", "qty": "1", "realizedPnl": "20", "commission": "0.05"},
    ])
    settle_closed_trade(ex, j, "XAUUSDT")
    t = j.trades()[0]
    assert t["outcome"] == "take profit" and t["exit"] == 120.0 and t["pnl"] == 19.9
    assert ex.cancelled  # leftover stop/target trigger removed


def test_settle_stop_loss_and_other(tmp_path):
    j = Journal(tmp_path)
    j.record_open(open_rec())
    settle_closed_trade(FakeEx([{"side": "SELL", "price": "90.1", "qty": "1", "realizedPnl": "-9.9", "commission": "0"}]), j, "X")
    assert j.trades()[0]["outcome"] == "stop loss"
    j2 = Journal(tmp_path / "b")
    j2.record_open(open_rec())
    settle_closed_trade(FakeEx([{"side": "SELL", "price": "105", "qty": "1", "realizedPnl": "5", "commission": "0"}]), j2, "X")
    assert j2.trades()[0]["outcome"].startswith("closed by bot")


def test_settle_waits_when_no_exit_fill_yet(tmp_path):
    j = Journal(tmp_path)
    j.record_open(open_rec())
    settle_closed_trade(FakeEx([{"side": "BUY", "price": "100", "qty": "1", "realizedPnl": "0", "commission": "0"}]), j, "X")
    assert j.unclosed() is not None
