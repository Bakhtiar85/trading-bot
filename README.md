# Gold (XAUUSDT) Trading Bot

Trades gold on **Binance Futures Demo (fake money)** using the three strategies in `LOGIC.docx`.
Real-money trading is blocked in the code on purpose.

A printable summary is in `BOT-GUIDE.pdf`.

## Quick start (Windows PowerShell)

```powershell
.\.venv\Scripts\Activate.ps1                      # activate the virtual environment
python -m bot.runner --once                       # dry run: logs what it WOULD do, no orders
python -m bot.runner --orders                     # live on the demo: places real demo orders
python -m bot.dashboard                           # trader web page on http://127.0.0.1:8012
python -m pytest -q                               # run the tests
```

On the server, pm2 starts both with one command: `pm2 start ecosystem.config.js`.

## Settings

**Every setting is in `bot/config.py`**, including the capital (`initial_capital`).
The end of that file has a plain-language guide to each setting. Print it with:

```powershell
python -m bot.config
```

Only secrets go in `.env`: `BINANCE_API_KEY`, `BINANCE_API_SECRET`, `DASH_PASSWORD` (optional `DASH_USER`).

> A small capital needs a smaller `fixed_lot`. With 0.01 lot and a $10 capital, the bot skips almost every setup.

## How a trade is decided

1. Strategy 1, 2 or 3 finds a setup (first valid wins).
2. Money rules pick take profit 5% or 10% of balance and RR 1:2 or 1:3, so the stop sits beyond the setup's invalidation level. If nothing fits, the trade is skipped.
3. The daily guard allows it: one open trade, 10 trades per day, 10% daily loss limit, no new trades 16:00-18:00 NY.
4. The order goes to Binance with a stop and a target.

## Code map

| File | Job |
|---|---|
| `bot/config.py` | All settings plus the guide |
| `bot/sessions.py` | New York time, trading day, sessions, no-trade window |
| `bot/risk.py` | Take profit, stop loss, lot size, RR choice |
| `bot/guard.py` | Daily limits and saved state |
| `bot/structure.py`, `bot/patterns.py` | Swings, trend, MSS, FVG, IFVG, breaker, sweeps |
| `bot/strategies/s1.py`, `s2.py`, `s3.py` | The three strategies |
| `bot/engine.py` | Combines guard, strategies and money rules |
| `bot/exchange/binance.py` | Binance Futures adapter (demo hosts only) |
| `bot/runner.py` | The main loop |
| `bot/journal.py` | Trade journal and heartbeat files in `data/` |
| `bot/dashboard.py`, `dashboard/` | Read-only password-protected web page for the trader |
| `deploy/` | Server files (pm2, systemd, Caddy) and `DEPLOY.md` |

## Dashboard

Shows whether the bot is running, balance, profit, win rate, a profit curve, every trade with its reason and chart,
and skipped setups. `/healthz` is open (no trading data) and returns 503 if the bot has been silent for 90 seconds.
Server setup is in `deploy/DEPLOY.md`.

## Status

- Verified on the demo: market entry with stop and target, closing, settling and journaling, for gold.
- Not yet seen: a stop or target firing by itself on a live setup.
- Not built: handling a trade still open at 16:00, backtest/replay, phone alerts, manual lot override above $250.
- Gold needs the Binance TradFi-Perps agreement accepted on the account (done on the demo).
