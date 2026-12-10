"""Run the bot against Binance. Safe by default.

  python -m bot.runner --once --initial-capital 500            # one dry cycle, no keys needed
  python -m bot.runner --initial-capital 500                   # dry-run loop (logs decisions only)
  python -m bot.runner --initial-capital 500 --orders          # sends orders to the DEMO/testnet (needs keys)

Without --orders nothing is ever sent to the exchange. With --orders, orders go
only to Binance's test hosts (fake money); the real exchange is refused.

initial_capital in bot/config.py (or --initial-capital) is the VIRTUAL balance used for TP/SL/lot sizing. The demo
wallet is large (e.g. 5,000 USDT) and would make a 5% target unreachable at
0.01 lot. Realized demo profit/loss is added to it.

Everything the trader should see goes to the journal folder (--data-dir), which
the dashboard (python -m bot.dashboard) reads.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import DEFAULT
from .engine import commit, decide
from .exchange.binance import DEMO, BinanceError, BinanceFutures
from .guard import DailyGuard
from .journal import Journal
from .sessions import weekend_flatten_due

log = logging.getLogger("bot")
ROOT = Path(__file__).resolve().parent.parent
SKIP_NOTES = ("no proper RR", "already traded")  # setups worth showing the trader


def load_env(path: Path) -> None:
    """Minimal .env reader (KEY=VALUE). Existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def chart_snapshot(data, signal, plan, n: int = DEFAULT.chart_candles) -> dict:
    """Compact picture of the setup so the dashboard can redraw it later."""
    candles = [[int(c.time.timestamp()), c.open, c.high, c.low, c.close] for c in data.get("1m")[-n:]]
    z = signal.zone
    return {
        "candles": candles,
        "entry": plan.entry, "sl": plan.sl, "tp": plan.tp,
        "invalidation": signal.invalidation,
        "zone": {"kind": z.kind, "low": z.low, "high": z.high} if z else None,
    }


def settle_closed_trade(ex, journal: Journal, symbol: str) -> None:
    """If a real trade was open and the position is now flat, journal its result."""
    t = journal.unclosed()
    if not t:
        return
    start = int(datetime.fromisoformat(t["time"]).timestamp() * 1000) - 5000
    fills = ex.fills_since(symbol, start)
    exit_side = "SELL" if t["direction"] == "buy" else "BUY"
    exits = [f for f in fills if f["side"] == exit_side]
    if not exits:
        return  # fills not visible yet; try again next cycle
    qty = sum(float(f["qty"]) for f in exits)
    exit_price = sum(float(f["price"]) * float(f["qty"]) for f in exits) / qty
    fees = sum(float(f.get("commission", 0)) for f in fills)
    gross = sum(float(f.get("realizedPnl", 0)) for f in fills)
    pnl = gross - fees
    sl, tp = t["sl"], t["tp"]
    tol = 0.2 * abs(tp - sl)
    if abs(exit_price - tp) <= tol:
        outcome = "take profit"
    elif abs(exit_price - sl) <= tol:
        outcome = "stop loss"
    else:
        outcome = "closed by bot (daily limit or manual)"
    ex.cancel_conditionals(symbol)  # remove the leftover SL/TP trigger
    sign = 1 if t["direction"] == "buy" else -1
    # Slippage in dollars; positive = worse than planned. Exit is measured against the stop or target it hit.
    exit_slip = None
    if outcome == "stop loss":
        exit_slip = (sl - exit_price) * sign * qty
    elif outcome == "take profit":
        exit_slip = (tp - exit_price) * sign * qty
    entry_slip = None
    if t.get("planned_entry") is not None and t.get("fill") is not None:
        entry_slip = (float(t["fill"]) - float(t["planned_entry"])) * sign * qty
    r2 = lambda v: None if v is None else round(v, 3)
    journal.record_close(t["id"], exit=round(exit_price, 2), pnl=round(pnl, 2), outcome=outcome,
                         fees=r2(fees), gross_pnl=r2(gross), exit_slip=r2(exit_slip), entry_slip=r2(entry_slip))
    log.info("TRADE CLOSED %s | %s | exit %.2f | P/L %.2f | fees %.2f", t["id"], outcome, exit_price, pnl, fees)


def cycle(ex, guard, args, journal: Journal, mem: dict) -> None:
    now = datetime.now(timezone.utc)
    data = ex.market_data(args.symbol, now)
    status = {"mode": "demo-orders" if args.orders else "dry-run", "symbol": args.symbol,
              "price": data.price, "tp_mode": "auto" if args.tp_pct is None else f"{args.tp_pct:.0f}%"}

    unrealized, positions = 0.0, 0
    if args.orders:
        acct = ex.account()
        wallet0 = journal.baseline(acct["wallet"])
        balance = args.initial_capital + (acct["wallet"] - wallet0)
        unrealized = acct["unrealized"]
        positions = 1 if ex.position_amount(args.symbol) > 0 else 0
        if not positions:
            settle_closed_trade(ex, journal, args.symbol)
    else:
        balance = args.initial_capital
    equity = balance + unrealized
    status.update(balance=round(balance, 2), equity=round(equity, 2), in_trade=bool(positions))

    def finish(note: str, **extra) -> None:
        status.update(note=note, trades_today=guard.state.trades_today, max_trades=DEFAULT.max_trades_per_day,
                      halted=guard.state.halted, last_error=None, **extra)
        journal.write_status(status)

    if guard.must_close_all(now, balance, equity):
        if not mem.get("halt_logged"):
            journal.record_event("halt", "Daily loss limit reached. Trading stops until 18:00 New York time.")
            mem["halt_logged"] = True
        if args.orders and positions:
            log.warning("daily loss limit reached: closing everything")
            ex.close_all(args.symbol)
        log.info("halted until next trading day (18:00 NY)")
        return finish("Halted: daily loss limit reached")
    mem["halt_logged"] = False

    if weekend_flatten_due(now, DEFAULT):
        if args.orders and positions:
            log.warning("weekend: gold market closes, closing the open trade")
            ex.close_all(args.symbol)
            journal.record_event("weekend", "Open trade closed before the weekend (gold market is closed Fri 17:00 - Sun 18:00 NY).")
        log.info("weekend: no trading")
        return finish("Weekend: gold market closed")

    d = decide(data, balance, equity, positions, guard, tp_pct=args.tp_pct, cfg=DEFAULT)
    if not d.trade:
        log.info("no trade: %s | price %.2f", d.reason, data.price)
        if any(n in d.reason for n in SKIP_NOTES) and mem.get("last_skip") != d.reason:
            journal.record_event("skipped", d.reason)
        mem["last_skip"] = d.reason
        return finish(d.reason)

    p, s = d.plan, d.signal
    log.info("SIGNAL %s %s | %s | entry %.2f SL %.2f TP %.2f RR 1:%d lot %.4f",
             s.strategy, p.direction.value.upper(), s.reason, p.entry, p.sl, p.tp, p.rr, p.lot)
    rec = dict(id=s.key, strategy=s.strategy, direction=p.direction.value, reason=s.reason,
               entry=round(p.entry, 2), sl=round(p.sl, 2), tp=round(p.tp, 2), rr=p.rr, tp_pct=p.tp_pct,
               lot=p.lot, tp_usd=round(p.tp_amount, 2), sl_usd=round(p.sl_amount, 2),
               dry_run=not args.orders, chart=chart_snapshot(data, s, p))
    if args.orders:
        res = ex.place_trade(args.symbol, p)
        rec.update(planned_entry=rec["entry"], fill=res["fill"], entry=round(res["fill"], 2), sl=res["sl"], tp=res["tp"], qty=res["qty"])
        log.info("ORDER PLACED qty %s fill %.2f SL %.2f TP %.2f", res["qty"], res["fill"], res["sl"], res["tp"])
    else:
        log.info("DRY RUN: no order sent")
    journal.record_open(rec)
    commit(guard, d)
    finish(f"Opened {s.strategy} {p.direction.value}" if args.orders else f"Paper signal {s.strategy} {p.direction.value}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default=DEFAULT.symbol, help="default: symbol in bot/config.py")
    ap.add_argument("--initial-capital", "--account-size", dest="initial_capital", type=float, default=DEFAULT.initial_capital,
                    help="capital for TP/SL/limits. Default: initial_capital in bot/config.py")
    ap.add_argument("--tp-pct", type=float, default=None, choices=DEFAULT.tp_pct_options,
                    help="fix the TP%% (5 or 10). Default: auto, 5%% first then 10%% if the stop needs more room")
    ap.add_argument("--orders", action="store_true", help="send orders to the Binance DEMO/testnet")
    ap.add_argument("--base-url", default=DEMO, help="demo/testnet host (real exchange is refused)")
    ap.add_argument("--interval", type=int, default=DEFAULT.poll_seconds, help="seconds between checks (default: poll_seconds in bot/config.py)")
    ap.add_argument("--once", action="store_true", help="run a single cycle and exit")
    ap.add_argument("--data-dir", default=str(ROOT / "data"), help="journal folder read by the dashboard")
    ap.add_argument("--state", default=None, help="guard state file (default: <data-dir>/guard.json)")
    args = ap.parse_args(argv)

    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    state_path = args.state or str(data_dir / "guard.json")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(ROOT / "bot.log", encoding="utf-8")],
    )
    load_env(ROOT / ".env")
    if args.initial_capital <= 0:
        log.error("initial capital must be above 0 (set initial_capital in bot/config.py)")
        return 2
    key, secret = os.environ.get("BINANCE_API_KEY", ""), os.environ.get("BINANCE_API_SECRET", "")
    if args.orders and not (key and secret):
        log.error("--orders needs BINANCE_API_KEY and BINANCE_API_SECRET (demo keys) in .env")
        return 2

    ex = BinanceFutures(key, secret, base_url=args.base_url)
    guard = DailyGuard.load(state_path)
    if guard.state.day_key and guard.state.capital != args.initial_capital:
        # Capital changed (or counters pre-date this check): today's start balance is wrong, so a "loss" would
        # be invented. Re-base it and clear the halt, but keep trades_today and the already-traded setups.
        log.warning("initial capital is now %.2f (counters were for %.2f): re-basing today's loss limit",
                    args.initial_capital, guard.state.capital)
        guard.state.start_balance = args.initial_capital
        guard.state.halted = False
    guard.state.capital = args.initial_capital
    journal = Journal(data_dir)
    mem: dict = {}
    log.info("start | symbol %s | virtual balance %.2f | TP %s | orders %s | host %s",
             args.symbol, args.initial_capital, "auto" if args.tp_pct is None else f"{args.tp_pct:.0f}%",
             "ON (demo)" if args.orders else "OFF (dry run)", ex.base)
    try:
        gap = ex.price_gap_pct(args.symbol) if args.orders else 0.0
        if gap > 0.5:
            log.warning("demo price differs from the real price by %.2f%%; structure uses real candles", gap)
    except Exception as e:  # noqa: BLE001
        log.warning("price gap check skipped: %s", e)

    while True:
        try:
            cycle(ex, guard, args, journal, mem)
            guard.save(state_path)
        except (BinanceError, OSError) as e:
            log.error("cycle failed: %s", e)
            _report_error(journal, mem, str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("unexpected error")
            _report_error(journal, mem, f"unexpected: {e}")
        if args.once:
            return 0
        time.sleep(args.interval)


def _report_error(journal: Journal, mem: dict, msg: str) -> None:
    """Keep the heartbeat fresh and show the error; log each new error once."""
    prev = journal.read_status() or {}
    journal.write_status({**prev, "note": "Error, will retry", "last_error": msg})
    if mem.get("last_error") != msg:
        journal.record_event("error", msg)
    mem["last_error"] = msg


if __name__ == "__main__":
    raise SystemExit(main())
