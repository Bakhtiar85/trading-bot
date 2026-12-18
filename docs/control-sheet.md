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

The bot reads columns **A–H** of a tab named **`Control`**, starting at row 2. Row 1 holds the
headers; anything in column **I** or beyond is ignored, so you can keep notes there.

| | A | B | C | D | E | F | G | H | I |
|---|---|---|---|---|---|---|---|---|---|
| **1** | Date | Mode | Reason | Lower | Upper | Levels | Capital | Stop-loss % | Notes |
| **2** | 2026-12-18 | HOLD | First start: checking logs | | | | | | Bot only reads A–H |
| **3** | 2026-12-19 | RUN | Start grid around 3670 | 3370 | 3970 | 7 | 35 | 10 | Suggestion from email |
| **4** | 2026-12-20 | RUN | Calm, inside range | | | | | | Blank D–H = keep grid |
| **5** | 2026-12-21 | HOLD | FOMC decision tomorrow | | | | | | |

Columns **A–C are required**; **D–H are optional** and change the grid (see below).

### Setting up the template (5 minutes)

1. **Name the tab `Control`.** A new sheet's tab is called `Sheet1`: right-click it at the bottom,
   choose **Rename**, and type `Control` exactly (capital C). A different name gives the error
   `Unable to parse range`.
2. **Paste the header and example rows.** Click cell **A1**, copy the block below, and paste. The
   columns separate automatically. Then delete the example rows (2–5) or change their dates.

   ```
   Date	Mode	Reason	Lower	Upper	Levels	Capital	Stop-loss %	Notes
   2026-12-18	HOLD	First start: checking logs						Bot only reads A-H
   2026-12-19	RUN	Start grid around 3670	3370	3970	7	35	10	Suggestion from email
   2026-12-20	RUN	Calm, inside range						Blank D-H = keep grid
   2026-12-21	HOLD	FOMC decision tomorrow
   ```

   If everything lands in column A, use **Data → Split text to columns** with separator **Tab**.
3. **Freeze the header:** View → Freeze → **1 row**.
4. **Make Mode a dropdown** so it can't be mistyped: select column **B** (B2 down) → **Data →
   Data validation → Add rule → Dropdown** with the options `RUN`, `HOLD`, `PAUSE`, `EXIT` →
   under *Advanced options* choose **Reject the input** → **Done**.
5. **Format the dates:** select column **A** → **Format → Number → Custom date and time** →
   `yyyy-mm-dd`. This only changes how dates look; the bot reads the date itself either way.
6. **Format D–H as plain numbers:** select columns **D–H** → **Format → Number → Number**. Don't
   use currency formatting or thousands separators in typed values: `3370`, not `$3,370`. (The bot
   copes with commas and `%`, but plain numbers avoid surprises.)
7. **Share it with the bot:** **Share** → paste the service account email (it looks like
   `name@project.iam.gserviceaccount.com`) → **Viewer** → untick *Notify* → **Share**. The bot
   only ever reads; it can't change your sheet.

### Your daily routine

- Add **one row per day**, below the previous ones, with **today's date** (Pakistan time).
- Choose the **Mode**, and write a short **Reason**. It's shown in emails, never interpreted.
- Leave **D–H blank**, unless you want to change the grid that day. To use the bot's daily
  suggestion, copy its Lower, Upper and Levels from the heartbeat email or status page into D–F.
- **Changing your mind during the day:** edit today's Mode, or add another row with today's date.
  The **last** row for a date wins. The bot notices within `CONTROL_POLL_MINUTES` (5 by default).
- **Forgot a day?** The bot uses `HOLD` (no new buys, sells continue) and emails you.

The bot reads A–H in one request every 5 minutes (about 300 small requests a day, far inside
Google's free limits).

### Common mistakes

| Problem | What you'll see | Fix |
|---|---|---|
| Tab isn't named `Control` | Log: `Unable to parse range`; bot uses `HOLD` | Rename the tab, or set `CONTROL_SHEET_RANGE` to match |
| Sheet not shared with the service account | Log: `403` / `The caller does not have permission`; bot uses `HOLD` | Share with the service account email as Viewer |
| Wrong `CONTROL_SHEET_ID` | Log: `404` / `Requested entity was not found` | Copy the ID between `/d/` and `/edit` in the sheet URL |
| Today's date typed as `18/12/2026` | "No row for today" email; bot uses `HOLD` | Use `2026-12-18` (or a real date from the date picker) |
| Mode typed as `Buy`, `Go`, … | "No valid entry" email; bot uses `HOLD` | Use the dropdown: only RUN, HOLD, PAUSE, EXIT |
| Capital above `.env` or a looser stop-loss | "Grid settings ignored" email; grid unchanged | Stay within the `.env` ceilings |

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
