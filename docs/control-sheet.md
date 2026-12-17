# Daily control sheet

You do the research and make the call; the bot follows your written decision. **No AI decides
anything.** The bot reads one row per day from a Google Sheet and accepts exactly four words.

| Mode | What the bot does |
|---|---|
| `RUN` | Normal grid trading inside the range set in `.env` |
| `HOLD` | No new buys (working buy orders are cancelled). Sells stay and are still placed, so profits can be taken |
| `PAUSE` | Cancel all orders; keep the coins |
| `EXIT` | Sell everything and **stop**. Like any stop, trading only restarts after you change the grid settings in `.env` and restart |

The hard safety rules always win, in every mode: the stop-loss, selling on a break below the range
(`BREAKOUT_BELOW_ACTION=SELL`) and never resuming automatically after a stop.

**If today's row is missing, has an unknown word, or the sheet can't be read,** the bot uses
`CONTROL_DEFAULT_MODE` (default `HOLD`) and emails you. A short outage doesn't flip the mode: if
today's row was already read successfully, that decision is kept. `EXIT` can never be the default.

Every change of mode is logged and emailed, and the current mode appears on the status page and
in the daily heartbeat email.

## The sheet

Create a Google Sheet with a tab named **`Control`**:

| | A | B | C | D | E | F | G | H |
|---|---|---|---|---|---|---|---|---|
| **1** | Date | Mode | Reason | Lower | Upper | Levels | Capital | Stop-loss % |
| **2** | 2026-12-18 | HOLD | FOMC decision tomorrow | | | | | |
| **3** | 2026-12-19 | RUN | New range after FOMC | 3370 | 3970 | 7 | 35 | 10 |
| **4** | 2026-12-20 | RUN | Calm | | | | | |

Columns **A–C are required**; **D–H are optional** and change the grid (see below).

- **Date:** the day the row applies to, in `CONTROL_TIMEZONE` (Pakistan time by default). Type it
  as `2026-12-18`; Sheets turns it into a real date, which is fine.
- **Mode:** tip: Data → Data validation → *Dropdown* with `RUN, HOLD, PAUSE, EXIT`, so you can't
  mistype it.
- **Reason:** one line for your own record. It's shown in emails, never interpreted.
- **Changing your mind during the day:** edit today's Mode, or add another row with today's date.
  The **last** row for a date wins. The bot notices within `CONTROL_POLL_MINUTES` (5 by default).

The bot reads all columns in one request every 5 minutes (about 300 small requests a day, far
inside Google's free limits).

## Changing the grid from the sheet (columns D–H)

Type values **only on the day you want a change**. A **blank cell means "keep the current
value"**, so row 4 above keeps the grid set on row 3.

| Column | Sets | Allowed |
|---|---|---|
| D Lower, E Upper | The grid range | Upper above Lower; every order must be at least Binance's $5 minimum |
| F Levels | Number of grid lines | Whole number 2–20; spacing must comfortably cover fees |
| G Capital | USDT the grid uses | Up to `CAPITAL_ALLOCATION_USDT` in `.env`, which is your **ceiling** (a typo like 3500 can't spend more than you allowed) |
| H Stop-loss % | Stop-loss | 1 up to `STOP_LOSS_PERCENT` in `.env`: the sheet can only make it **tighter** |

The trading pair and the safety switches (`BREAKOUT_*`, `CONFIRM_CHECKS`) stay in `.env` on purpose.

**What happens when you type new values:**

1. The bot checks them. If anything is wrong, it **ignores the values**, keeps its current grid,
   and emails you once saying exactly what's wrong. Today's mode still applies.
2. A valid change becomes **pending**, and you get an email.
3. It starts as a **fresh session**, cancelling the old grid's open orders and keeping the old
   session's record in `data/`, as soon as it's safe:
   - the bot **holds no coins** (it never sells to make room; that's your call);
   - the price is **inside the new range**;
   - **enough USDT is available** for the new capital;
   - today's mode isn't `EXIT`.
4. Orders are placed when the mode is `RUN`.

**To switch right away while the bot holds coins:** set today's Mode to `EXIT` (it sells
everything), then add a new row for today with `RUN` and the new values. The last row for a date
wins.

**After a stop** (stop-loss, sell below range, or `EXIT`), the bot stays stopped while the sheet
shows the same grid. Typing a **different** grid with `RUN` is your deliberate decision to start
again, the same as editing `.env` and restarting.

A pending change is kept until it starts, even on days your row leaves D–H blank. To cancel it,
type the current values back in.

**Range suggestion:** every day the bot computes a suggested range: ±8% around the current price,
with the most levels that fit your capital (spacing at least 1.5%). It also shows the asset's
typical daily move. You'll find it in the daily heartbeat email, on the status page, and in
"settings ignored" emails. It's arithmetic, not advice: copy it into D–F if you agree. Why ±8%:
over a year of backtests on PAXG and BTC it was the most consistent choice. Volatility-based
sizing helped one asset and hurt the other, and wider ranges were worse on both.

## One-time setup (about 15 minutes)

The bot reads the sheet as a **service account**, a robot Google identity that you give
**view-only** access to this one sheet. It can't see anything else in your Google account.

1. Go to <https://console.cloud.google.com/> and create a project (e.g. `grid-bot`).
2. **APIs & Services → Library**, search **Google Sheets API**, click **Enable**.
3. **APIs & Services → Credentials → Create credentials → Service account.** Name it
   `grid-bot-reader`, skip the optional role steps, click **Done**.
4. Open the new service account → **Keys → Add key → Create new key → JSON**. A `.json` file
   downloads. **Treat it like a password.**
5. Copy the service account's email (looks like `grid-bot-reader@<project>.iam.gserviceaccount.com`).
   In your sheet click **Share**, paste that email, choose **Viewer**, untick "Notify", **Share**.
6. Put the key on the VPS (from your PC):
   ```bash
   ssh ubuntu@51.79.220.79 "mkdir -p /home/ubuntu/trading-bot/secrets"
   scp grid-bot-xxxx.json ubuntu@51.79.220.79:/home/ubuntu/trading-bot/secrets/google-service-account.json
   ssh ubuntu@51.79.220.79 "chmod 600 /home/ubuntu/trading-bot/secrets/google-service-account.json"
   ```
   Then delete the downloaded copy from your PC's Downloads folder.
7. In the VPS `.env`, set `CONTROL_SHEET_ID` to the long ID from the sheet's URL
   (`docs.google.com/spreadsheets/d/<THIS PART>/edit`), and check the other `CONTROL_*` values.
8. `pm2 restart grid-bot`. The log shows `Daily control sheet enabled`, and the Started email
   shows today's control mode.

**Troubleshooting:** a `403` error in the log means the sheet isn't shared with the service
account email. `404` usually means a wrong `CONTROL_SHEET_ID`. `Unable to parse range` means the
tab isn't named `Control` (or `CONTROL_SHEET_RANGE` doesn't match it).

## Daily research checklist (gold / PAXG)

About 10 minutes, from reliable free sources. Facts only; ignore social media and Telegram tips.

| # | Check | Where | Why it matters |
|---|---|---|---|
| 1 | PAXG price vs spot gold (XAU/USD) | Binance app; TradingView `XAUUSD` | PAXG should track gold closely; a big gap is a warning sign |
| 2 | Trend: price vs its 50-day and 200-day moving averages | TradingView chart → indicator "Moving Average" (50 and 200) | Below both and falling = downtrend, where the grid does worst |
| 3 | US Dollar Index (DXY) this week | TradingView `DXY` | A stronger dollar usually pushes gold down |
| 4 | US 10-year real yield | FRED: search **DFII10** (fred.stlouisfed.org) | Rising real yields usually pressure gold |
| 5 | Big events in the next 48 hours: FOMC, CPI, PCE, NFP | Investing.com or ForexFactory economic calendar; federalreserve.gov | Gold can move 2-3% in minutes |
| 6 | Major gold news (central-bank buying, geopolitical shocks) | Reuters, AP, Kitco News, World Gold Council (gold.org) | Explains big moves |
| 7 | Binance notices about PAXG or maintenance | Binance → Announcements | Delisting, maintenance, restrictions |

**A starting framework** for turning that into a mode (your judgement, not advice):

- A big event (#5) within 24 hours → `HOLD` or `PAUSE`.
- Price below both moving averages and falling (#2) → `HOLD`.
- Calm, sideways or rising, no big events → `RUN`.
- Anything alarming (#1 gap, #7 notice, a major shock) → `PAUSE` or `EXIT`.
