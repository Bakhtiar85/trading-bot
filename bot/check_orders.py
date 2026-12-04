"""One-off order-path check on the Binance DEMO account (fake money).

  python -m bot.check_orders                              # buy 1 oz gold with SL/TP, verify, close, verify settlement
  python -m bot.check_orders --symbol BTCUSDT --qty 0.01  # same mechanics on another contract

Proves, with real Binance responses, that: the market order fills, the stop-loss
and take-profit orders are accepted and visible, closing cancels them and flattens
the position, and the closed trade is recorded with its profit/loss.
The trade is journaled in a scratch folder, not in the trader's real history.
Refuses to run if a position is already open. Always closes what it opened.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
import time

from .config import DEFAULT
from .exchange.binance import DEMO, BinanceError, BinanceFutures
from .journal import Journal
from .risk import Direction, TradePlan, build_plan
from .runner import ROOT, load_env, settle_closed_trade



def step(msg: str) -> None:
    print(f"\n>> {msg}")


def open_triggers(ex: BinanceFutures, symbol: str):
    """Open stop/take-profit trigger orders, from whichever endpoint answers."""
    out = {}
    for path in ("/fapi/v1/openAlgoOrders", "/fapi/v1/openOrders"):
        try:
            res = ex._call("GET", ex.base, path, {"symbol": symbol}, signed=True)
            out[path] = res
        except BinanceError as e:
            out[path] = f"error {e.code}: {e.msg}"
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default=DEFAULT.symbol)
    ap.add_argument("--qty", type=float, default=None, help="units to trade (default: the bot's 0.01 lot = 1 oz of gold)")
    args = ap.parse_args(argv)
    SYMBOL = args.symbol
    logging.basicConfig(level=logging.WARNING)
    load_env(ROOT / ".env")
    key, secret = os.environ.get("BINANCE_API_KEY", ""), os.environ.get("BINANCE_API_SECRET", "")
    if not (key and secret):
        print("No keys in .env"); return 2
    ex = BinanceFutures(key, secret, base_url=DEMO)  # trading host is locked to demo/testnet
    journal = Journal(tempfile.mkdtemp(prefix="check_orders_"))
    ok = True
    opened = False
    try:
        step(f"Account on {ex.base}")
        acct = ex.account()
        print(acct)
        if ex.position_amount(SYMBOL) > 0:
            print("A position is already open on", SYMBOL, "- not touching it."); return 3

        price = ex.last_price(SYMBOL, ex.base)
        if args.qty is None:
            step("Plan: BUY 1 oz, 1:2 RR, 5% target on a virtual 500 account")
            plan = build_plan(Direction.BUY, price, 500, rr=2, tp_pct=5)
        else:
            step(f"Plan: BUY {args.qty} {SYMBOL}, stop 0.5% below, target 1% above (mechanics check only)")
            plan = TradePlan(Direction.BUY, price, price * 0.995, price * 1.01, args.qty / ex.cfg.contract_size,
                             0.0, 0.0, 2.0, 0.0)
        print(f"price {price:.2f} -> SL {plan.sl:.2f}  TP {plan.tp:.2f}  qty {plan.lot * ex.cfg.contract_size}")

        step("Placing the trade")
        res = ex.place_trade(SYMBOL, plan)
        opened = True
        print({k: res[k] for k in ("qty", "fill", "sl", "tp")})
        print("entry order status:", res["entry_order"].get("status"))
        print("SL order response:", {k: res["sl_order"].get(k) for k in ("algoId", "orderId", "algoStatus", "status", "orderType", "type")})
        print("TP order response:", {k: res["tp_order"].get(k) for k in ("algoId", "orderId", "algoStatus", "status", "orderType", "type")})
        journal.record_open(dict(id="CHECK:buy:1", strategy="S3", direction="buy", reason="Forced order-path check",
                                 entry=res["fill"], sl=res["sl"], tp=res["tp"], rr=2, tp_pct=5, lot=0.01,
                                 dry_run=False))
        time.sleep(1.5)
        pos = ex.position_amount(SYMBOL)
        print("position size now:", pos); ok &= pos > 0

        step("Protective orders visible on Binance?")
        trig = open_triggers(ex, SYMBOL)
        for path, val in trig.items():
            n = len(val) if isinstance(val, list) else None
            print(f"{path}: {'%d order(s)' % n if n is not None else val}")
        seen = sum(len(v) for v in trig.values() if isinstance(v, list))
        print("RESULT:", "stop/target orders found" if seen >= 2 else "WARNING: fewer than 2 protective orders found"); ok &= seen >= 2

        step("Closing the trade")
        ex.close_all(SYMBOL)
        time.sleep(1.5)
        pos = ex.position_amount(SYMBOL)
        print("position size after close:", pos); ok &= pos == 0
        left = open_triggers(ex, SYMBOL)
        left_n = sum(len(v) for v in left.values() if isinstance(v, list))
        print("protective orders left open:", left_n); ok &= left_n == 0
        opened = False

        step("Journaling the result (same code the bot uses)")
        settle_closed_trade(ex, journal, SYMBOL)
        t = journal.trades()[0]
        print({k: t.get(k) for k in ("exit", "pnl", "outcome")}); ok &= t.get("pnl") is not None
    except Exception as e:  # noqa: BLE001
        ok = False
        print("\nFAILED:", type(e).__name__, e)
    finally:
        if opened:
            step("Cleanup: closing anything left open")
            try:
                ex.close_all(SYMBOL); print("closed")
            except Exception as e:  # noqa: BLE001
                print("CLEANUP FAILED, close it by hand on the demo site:", e)
    print("\n==> ALL CHECKS PASSED" if ok else "\n==> SOME CHECKS FAILED (see above)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
