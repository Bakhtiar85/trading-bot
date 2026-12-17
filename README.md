# Binance Grid Trading Bot

A TypeScript grid trading bot for Binance **spot**. It buys and sells within a fixed price range you set. Its safety rules are hard-coded, and it emails you when something notable happens.

- **Trading decisions are plain code.** No AI or LLM places, cancels, or decides anything.
- **Claude is used for one thing only:** writing a short plain-English summary for incident emails, *after* the bot has already acted. It is given no tools, and nothing it writes is ever read by trading code. If Claude is slow, fails, or isn't configured, the email goes out with a template summary instead.
- **Safe by default.** `BINANCE_USE_TESTNET=true` in `.env.example`, so a fresh clone trades fake money.

> ⚠️ **API key permissions: disable withdrawals.**
> When you create the Binance API key, enable only **"Enable Reading"** and **"Enable Spot & Margin Trading"**. **Never tick "Enable Withdrawals".** The bot never needs it, and a leaked key that can withdraw can empty your account. On mainnet the bot checks the key at startup and **refuses to run** if withdrawals are enabled. Restricting the key to your VPS's IP address is also strongly recommended.

---

## Contents

1. [How it works](#how-it-works)
2. [Safety rules](#safety-rules)
3. [Setup](#setup)
4. [Getting Binance testnet API keys](#getting-binance-testnet-api-keys)
5. [Running on testnet vs mainnet](#running-on-testnet-vs-mainnet)
6. [Running with PM2](#running-with-pm2)
7. [Logs and state](#logs-and-state)
8. [Emails you will receive](#emails-you-will-receive)
9. [After a pause or stop: resuming](#after-a-pause-or-stop-resuming)
10. [Daily control sheet](#daily-control-sheet)
11. [Backtesting](#backtesting)
12. [Project structure](#project-structure)
13. [Design decisions and assumptions](#design-decisions-and-assumptions)

---

## How it works

`GRID_LEVELS` price lines are spaced evenly from `GRID_LOWER_BOUND` to `GRID_UPPER_BOUND`, including both bounds. Each gap between two adjacent lines is a **slot**. `CAPITAL_ALLOCATION_USDT` is split equally across the slots (10 levels = 9 slots).

At any moment, each slot is doing one of two things:

- **Holding USDT** and waiting to **buy** at its lower line, or
- **Holding coins** and waiting to **sell** them at its upper line.

When a buy fills, that slot places a sell one line higher. When a sell fills, it places a buy one line lower. Each completed buy→sell round trip earns the grid spacing, minus fees.

**At startup**, slots whose lower line is below the current price start by waiting to buy. The slots above the price need coins to sell, so the bot market-buys exactly that amount once, up front. This is the same approach Binance's own grid bot uses.

Every `CHECK_INTERVAL_SECONDS` the bot:

1. fetches the price;
2. checks its orders for fills and flips any filled slots;
3. runs the safety rules;
4. places any missing orders (only while RUNNING);
5. sends the heartbeat email when it's due.

## Safety rules

These are implemented as plain `if`/`else` code in [src/risk/index.ts](src/risk/index.ts) and carried out by [src/bot/index.ts](src/bot/index.ts).

| # | Trigger | What the bot does |
|---|---|---|
| 1 | Price goes above `GRID_UPPER_BOUND` or below `GRID_LOWER_BOUND` | Cancels all its open grid orders, sets status **PAUSED**, emails you. It does **not** sell. **Exception:** with `BREAKOUT_BELOW_ACTION=SELL`, a break *below* the range sells everything and sets **STOPPED** instead, so the bot doesn't hold coins that keep falling. |
| 1b | Any rule above or below fires | It must fire on `CONFIRM_CHECKS` checks in a row (default 2) before the bot acts, so a single spiky price print can't pause the grid or force a sale. The cost is about one check (1 minute) of delay. |
| 2 | The bot's holdings (USDT + coins at current price) fall `STOP_LOSS_PERCENT` % or more below `CAPITAL_ALLOCATION_USDT` | Sets status **STOPPED**, cancels all grid orders, **market-sells all coins the bot holds**, emails you. |
| 3 | After PAUSED or STOPPED | The bot **never resumes by itself**, including after restarts. There is no auto-recentering. See [resuming](#after-a-pause-or-stop-resuming). |
| 4 | API key can withdraw (mainnet) | Refuses to start. |

How the ordering is guaranteed:

- The new status (PAUSED/STOPPED) is written to disk **before** any exchange action, so a crash halfway through can never leave the bot thinking it may keep trading.
- Emails and Claude are called **only after** the protective action. They have their own timeouts, and their errors are swallowed, so they can never block or undo a stop-loss.
- If the stop-loss sell itself fails (for example, the exchange is down), the bot stays STOPPED and **retries the sell on every check**. It also retries on restart. The email tells you it failed.
- **A timed-out sell can never cause a double sell.** Before each stop-loss sell is sent, its ID is saved to disk. If Binance's response is lost, or Binance reports "execution status unknown", the bot looks that order up by ID before sending anything else. If it still can't tell what happened, the order stays marked as pending, including across restarts, and is settled first on the next check. A partly filled sell is recorded as partly filled, and the remainder is sold on the next check.
- **The stop-loss also applies while PAUSED.** Coins held after a breakout below the range can keep falling. Selling them is protective, not a return to trading.

## Setup

Requirements: Node.js 18+ (tested on 24), npm, and PM2 on the VPS (`npm install -g pm2`).

```bash
git clone <this repo> && cd trading-bot
npm install
cp .env.example .env        # then edit .env
npm test                     # grid calculation tests
npm run typecheck            # tsc --noEmit
npm run build                # compiles to dist/
```

Fill in `.env`. At minimum you need `BINANCE_API_KEY`, `BINANCE_API_SECRET`, `GRID_LOWER_BOUND`, `GRID_UPPER_BOUND`, and `CAPITAL_ALLOCATION_USDT`. Every variable is explained in [.env.example](.env.example). Three extra optional variables, beyond the original spec:

- `HEARTBEAT_INTERVAL_HOURS` (default 24)
- `DATA_DIR` (default `./data`)
- `LOG_DIR` (default `./logs`)

**Choosing values.** The bot checks all of these at startup and exits with a clear error if they're wrong.

- Each slot's order must meet Binance's minimum order size. For BTCUSDT that is roughly 5 USDT, so `CAPITAL_ALLOCATION_USDT / (GRID_LEVELS - 1)` must be comfortably above 5.
- The spacing between lines should be well above 0.2%, which is the fee for a round trip at 0.1% per side. Otherwise every trade loses money; the bot logs a warning if it isn't.
- When a new session starts, you need at least `CAPITAL_ALLOCATION_USDT` free USDT in the account.

**Email (SMTP).** Any SMTP provider works. With Gmail, create an [App Password](https://myaccount.google.com/apppasswords) and use `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=465`, `SMTP_USER=<your gmail>`, `SMTP_PASS=<app password>`. If you leave all SMTP variables blank, emails are only written to the log. That is fine for a first testnet run.

**Claude.** Put an Anthropic API key in `ANTHROPIC_API_KEY`. It's optional; without it, incident emails use a template summary.

## Getting Binance testnet API keys

1. Go to **https://testnet.binance.vision** and log in with GitHub.
2. Click **Generate HMAC_SHA256 Key**, give it a label, and copy the **API Key** and **Secret Key**. The secret is shown only once.
3. Put them in `.env` as `BINANCE_API_KEY` / `BINANCE_API_SECRET`, with `BINANCE_USE_TESTNET=true`.
4. The testnet account starts pre-funded with test USDT and BTC. It is periodically reset by Binance, which wipes your balances and orders. If that happens, delete `data/state.json` and restart.

Note: these are **Spot Testnet** keys (`testnet.binance.vision`). Binance's newer "Demo Trading" (`demo-api.binance.com`) uses different keys and is not what this bot connects to.

## Running on testnet vs mainnet

| | Testnet | Mainnet |
|---|---|---|
| `.env` | `BINANCE_USE_TESTNET=true` | `BINANCE_USE_TESTNET=false` |
| API host | `https://testnet.binance.vision` | `https://api.binance.com` |
| Keys from | testnet.binance.vision | binance.com → Account → API Management |
| Email subjects | `[GridBot TESTNET] …` | `[GridBot LIVE] …` |

Run on testnet first, for at least a few days. Then, to switch:

1. Create a mainnet API key with **withdrawals disabled** (IP-restricted is recommended).
2. Set `BINANCE_USE_TESTNET=false` and the new keys in `.env`.
3. `npm run build && pm2 restart grid-bot`.

Changing `BINANCE_USE_TESTNET` automatically starts a new session with fresh state. The previous state file is archived.

Run it directly (foreground) for a quick look:

```bash
npm run build && npm start      # Ctrl+C to stop cleanly
```

## Running with PM2

```bash
npm run build
pm2 start ecosystem.config.js   # starts "grid-bot"
pm2 logs grid-bot               # live logs
pm2 status
pm2 restart grid-bot            # after changing .env (rebuild first if code changed)
pm2 stop grid-bot               # graceful stop (open grid orders stay on Binance)
pm2 save && pm2 startup         # survive VPS reboots (run the command it prints)
```

The [ecosystem.config.js](ecosystem.config.js) settings:

- Auto-restart is on, with exponential back-off, so a persistent failure doesn't hammer the API or your inbox.
- At most 15 rapid restarts.
- A single instance only. Never run two copies against the same account and state.

**Stopping the bot does not cancel its orders.** They stay on Binance and keep working. Fills that happen while the bot is down are picked up when it restarts. To take everything off the exchange, cancel the orders in the Binance UI.

### Hosting on Render (or similar platforms)

PM2 on a VPS is the intended setup. If you deploy to Render instead:

- **Prefer a Background Worker**, which needs no port. If you use a **Web Service**, Render requires the process to listen on `$PORT`. When `PORT` is set, the bot starts a small health endpoint: `GET /health` returns `200` while the check loop is alive and `503` while starting or if the loop has stalled. Failing checks (e.g. Binance or the network is down) still return `200`, because a restart can't fix an outage and would only crash-loop on the startup price check; outages are emailed instead and show up in the body as `consecutiveFailures` and `lastSuccessAt`. It reports only status and timestamps, never balances. Set it as Render's health-check path. On a VPS, `PORT` is normally unset and no port is opened.
- **Attach a persistent disk and point `DATA_DIR` at it** (for example, `DATA_DIR=/var/data`). Render's normal filesystem is wiped on every deploy and restart. Without a persistent disk, `state.json` is lost. A PAUSED or STOPPED bot would then forget it was halted and start a fresh grid, breaking safety rule 3. It would also lose track of its open orders.
- **Don't use the free Web Service tier.** It sleeps after about 15 minutes without incoming HTTP traffic, and while asleep the bot stops checking prices and the stop-loss can't fire.
- Set the build command to `npm ci && npm run build` and the start command to `node dist/index.js`. PM2 isn't needed there, because Render restarts the process itself.

## Status page (check from your phone)

This is an optional, password-protected page showing the bot's status, equity, drawdown, check health and recent logs. It refreshes every 60 seconds and is **read-only**: it has no buttons to pause, resume or trade, so a leaked password can't move money.

| URL | Shows | Password |
|---|---|---|
| `/` | Mobile page. `?level=warn` or `?level=error` filters the logs; `?lines=500` shows more. | Yes |
| `/api/status` | Status as JSON | Yes |
| `/api/logs?level=warn&lines=200` | Log entries as JSON | Yes |
| `/health` | Is it alive? No details. | No |

**1. Enable it in the bot.** Set `STATUS_PASSWORD` in `.env` (at least 12 characters), then `pm2 restart grid-bot`. It listens on `127.0.0.1:8080`, so it's not reachable from the internet yet. That's intentional: without HTTPS the password would travel unencrypted.

**2. Add HTTPS with Caddy and sslip.io.** No account or domain is needed. `sslip.io` is a free public service: a name like `51-79-220-79.sslip.io` always points to the IP `51.79.220.79`. Caddy automatically gets a real HTTPS certificate for that name. On the VPS (Ubuntu/Debian), replace the dashed IP with your own:

```bash
sudo apt update && sudo apt install -y caddy
printf '51-79-220-79.sslip.io {\n    reverse_proxy 127.0.0.1:8080\n}\n' | sudo tee /etc/caddy/Caddyfile
sudo systemctl reload caddy
sudo ufw allow 80,443/tcp    # only if the ufw firewall is enabled
```

**3. Open `https://51-79-220-79.sslip.io` on your phone.** The browser asks for a username and password. The username can be anything; the password is your `STATUS_PASSWORD`. Your browser can save it, and you can add the page to your home screen.

Protections:

- After 5 wrong passwords, that address is blocked for 15 minutes, and each failed attempt is logged.
- Password comparisons are constant-time.
- Pages are never cached.
- If the page fails to start (for example, the port is already in use), the bot logs it and keeps trading without the page.

If the certificate step ever fails, run `journalctl -u caddy -n 50`. The usual cause is ports 80/443 being blocked by a firewall, including OVH's network firewall in the OVH control panel.

## Logs and state

| What | Where |
|---|---|
| Structured JSON logs, rotated daily, 20 MB max per file, kept 30 days | `logs/gridbot-YYYY-MM-DD.log` |
| PM2 stdout/stderr capture | `logs/pm2-out.log`, `logs/pm2-error.log` |
| Bot state: status, per-slot orders, bot ledger | `data/state.json` |
| Archived state from previous sessions | `data/state-<session>-<status>-<timestamp>.json` |

`state.json` is written atomically (temp file + rename) after every change. If it is ever corrupt, the bot refuses to start rather than guess, because a corrupt file could be hiding a STOPPED status. Inspect it, then move it aside to start fresh.

Set `LOG_LEVEL=debug` to log price, equity, and drawdown on every check.

## Emails you will receive

| Email | When | Claude summary? |
|---|---|---|
| **Started** | Every time the process starts | No |
| **Price left the grid range – PAUSED** | Rule 1 | Yes |
| **Price left the grid range (alert only)** | `BREAKOUT_PAUSE=false`; once per excursion outside the range | Yes |
| **Stop-loss triggered – STOPPED** | Rule 2; again if a failed stop-loss sell later succeeds | Yes |
| **CRASH – bot process exiting** | Unhandled error, sent just before the process exits | No; sent immediately to be fast |
| **Bot restarted after a crash** | First start after an unclean exit | Yes |
| **Heartbeat** | Every `HEARTBEAT_INTERVAL_HOURS` (default daily) | No |
| Crash-style warning | 5 consecutive failed checks, e.g. the exchange is unreachable. The bot keeps retrying. | No |
| **WARNING: Account balance is below the bot ledger** | The every-10-minutes balance check finds your account holds less than the bot thinks it does, by more than the larger of 0.50 USDT and 1% of capital, on two checks in a row. Alert only: nothing is changed or traded. Extra funds in the account never trigger it. | No |

Claude summaries are 3–5 sentences, written for a non-expert. They only describe what already happened and always end with *"This is not financial advice; you may want a second opinion before making further decisions."* The exact numbers are always listed under the summary as well.

If you haven't received a heartbeat when one was due, assume the bot is down and check `pm2 status`.

## After a pause or stop: resuming

The bot will not trade again on its own. Restarting alone does nothing: the state file says PAUSED/STOPPED, so the bot stays halted. It keeps running only to send heartbeats and, if STOPPED with an unfinished sell, to retry that sell.

To start trading again:

1. Review what happened (the incident email and the logs).
2. **Change the grid config in `.env`**, typically `GRID_LOWER_BOUND` / `GRID_UPPER_BOUND` for a new range. A new session starts when any of these differs from the halted session: `TRADING_PAIR`, `GRID_LOWER_BOUND`, `GRID_UPPER_BOUND`, `GRID_LEVELS`, `CAPITAL_ALLOCATION_USDT`, `STOP_LOSS_PERCENT`, `BINANCE_USE_TESTNET`.
3. Restart: `pm2 restart grid-bot`.

The old state file is archived and any of its remaining open orders are cancelled. If you also changed `TRADING_PAIR`, the bot logs the old session's order-ID prefix instead, and you cancel those orders in the Binance UI.

**Coins left over from a PAUSED session are not sold, and the new session does not manage them.** They stay in your account for you to handle. The new session starts from `CAPITAL_ALLOCATION_USDT` of free USDT. If you really want to restart with identical settings, stop the bot, move `data/state.json` aside, and start it again.

## Daily control sheet

Optional: steer the bot each day from a Google Sheet that **you** fill in, one row per day with a date, a mode (`RUN`, `HOLD`, `PAUSE` or `EXIT`) and a reason. The bot reads it every 5 minutes with read-only access, accepts only those four words, and falls back to `HOLD` if today's row is missing or unreadable. The stop-loss and breakout rules always win. No AI is involved: the decision is yours.

Optional columns (Lower, Upper, Levels, Capital, Stop-loss %) change the grid. They're validated, never exceed the `.env` ceilings, and start as a fresh session once the bot holds no coins. Each day the bot also suggests a range (±8%, chosen by backtest) that you can copy in.

Setup, the sheet layout and a daily research checklist: [docs/control-sheet.md](docs/control-sheet.md).

## Backtesting

Test a strategy on past prices before risking money. The backtester replays historical 1-minute BTC/USDT candles and simulates each strategy with the same fees, slippage, $5 minimum order and lot rounding as the live bot. It uses only Binance's public market data: no API key, no orders, and nothing on the VPS.

```bash
npm run backtest -- --from 2026-05-21 --to 2026-11-20 --capital 40
npm run backtest -- --help            # all options
```

| Strategy | What it does |
|---|---|
| `grid` | The live bot's grid. It uses the bot's own planning and risk code, so it pauses on a breakout and keeps the coins. |
| `grid-exit` | The same grid, but it sells everything when the price breaks *below* the range. |
| `bos-1m` / `bos-15m` / `bos-1h` | Structure break on 1-minute, 15-minute or 1-hour candles. It buys when a candle closes above the last swing high and sells when one closes below the last swing low. A swing is a candle higher (or lower) than the `--swing` candles on each side; it's only known that many candles later, and the simulation never looks ahead. |
| `hold` | Buy at the start and hold. This is the baseline. |

**How to read the results:**
- **Return / Final:** the result after fees.
- **Max DD:** the worst fall from a peak.
- **Sells / Win %:** closed positions, and the share that made money.
- **In mkt:** the share of time spent holding BTC.

Every simulated trade is saved to `data/backtests/*-trades.csv`. Downloaded candles are cached per day in `data/klines/`; the first run over 6 months downloads about 260,000 candles and takes a few minutes.

**Limits of the simulation:**
- **Fills are approximate.** Limit orders fill when a candle touches their price, and market orders fill at the next candle's open plus slippage.
- **Fees are counted the BNB way:** they're subtracted from equity, not from the traded balances. With the stop-loss off, a strategy that trades too much can show negative equity, meaning the fees would have exceeded the capital.
- **Past results don't predict future ones.** Don't tune settings until the past looks good; check them on a different period.

## Project structure

```
src/
  config/          .env → validated, typed Config; config fingerprint
  exchange/        typed Binance wrapper: price, filters, balances, place/cancel/query orders
  grid/            pure grid math (levels, slot sizes, rounding) + grid.test.ts
  risk/            pure safety-rule evaluation + persisted state store (state.ts)
  ai/              generateIncidentSummary(context) → text only
  notifications/   Nodemailer mailer, summary-with-fallback, email formatting, Notifier
  bot/             orchestration loop, fills, safety actions, heartbeat
  types/           shared interfaces (GridConfig, RiskConfig, OrderState, IncidentContext, …)
  logger.ts        Winston: console + daily-rotating JSON file
  health.ts        optional GET /health endpoint, only when PORT is set
  status/          optional password-protected, read-only status + logs page
  backtest/        historical simulator: data download/cache, strategies, report, CLI
  control/         optional daily control sheet: Google Sheets reader + RUN/HOLD/PAUSE/EXIT
  index.ts         entrypoint, crash + signal handlers
```

## Design decisions and assumptions

These are choices made where the spec was open:

- **`GRID_LEVELS` counts price lines, including both bounds.** 10 levels means 9 slots, and capital is split equally across the slots. Lines are spaced arithmetically (equal price gaps), not geometrically.
- **The initial coin purchase is a market buy** of exactly the coins that the slots above the current price need.
- **Drawdown is measured on the bot's own ledger, not the whole account.** The ledger tracks the USDT and coins the bot started with and traded. Equity = USDT + coins × current price, and drawdown = (capital − equity) / capital. Other funds in your account are ignored, and **the stop-loss only sells coins the bot bought**, never your other holdings.
- **Fees are read from Binance, not guessed.** On every fill, the bot looks up the fee Binance actually charged and records the exact amounts. Each sell offers exactly the coins its buy delivered, rounded down to Binance's lot step, and never more than the account holds. **Turn on "Use BNB to pay fees"** in Binance and keep a little BNB: the fee then isn't taken from the coins you buy, so the full amount gets sold, and fees are 25% cheaper. BNB fees come from outside the bot's capital, so the ledger doesn't count them, which makes reported equity very slightly optimistic. If the fee lookup ever fails, the bot falls back to assuming 0.1% was taken from the coins.
- **`BREAKOUT_BELOW_ACTION=SELL` is recommended.** In the November 2026 live run, the default (pause and keep the coins) held BTC while it kept falling, until the stop-loss fired at −15%. Replaying the same period in the backtester, selling on the break below the range would have lost about −6%. In calmer periods the two settings performed the same. The default stays `PAUSE` so existing setups don't change silently.
- **`BREAKOUT_PAUSE=false` means alert-only.** You get one email per time the price leaves the range, and the grid orders stay in place (they simply stop filling beyond the range). The stop-loss is **always** active. `true` (the default) is strongly recommended.
- **A session that starts with the price outside the range goes straight to PAUSED** without placing orders, and you get an email.
- **Orders are tracked by client order ID, reserved before sending.** Each order's ID is saved to disk before the order is sent, and every ID starts with `gb-<sessionId>-`. So after a crash, the bot can always tell whether an order reached Binance, and it can find and cancel any stray orders of its own. Orders you place manually are never touched.
- **Orders cancelled outside the bot** (for example, by you in the UI) are re-placed on the next check, with any partial fill booked to the ledger.
- **A config error** (bad `.env`) logs and exits without emailing, since the SMTP settings may be what's broken. PM2 will retry a limited number of times.
- **Claude model:** `claude-opus-5` at low effort, with server-side refusal fallbacks enabled, a 45 s hard timeout, and one retry. Any failure falls back to the template.
- **Floating-point numbers are used** for prices and quantities, with all values sent to Binance rounded to the symbol's tick and step sizes. That precision is ample for spot grid sizes.
- **Only USDT-quoted pairs are supported**, because capital, drawdown, and emails are all in USDT.

**Limitations:** no backtesting; spot only (no margin or futures); one pair per process; polling-based fill detection (a fill is noticed within one check interval).

> This software trades real money when mainnet is enabled. Grid bots lose money in strong trends, and the stop-loss sells at market price, which can be worse than the trigger price in a fast move. Test thoroughly on testnet. Nothing here is financial advice.

scp -r ubuntu@AB.FG.UIJ.ZZ:/home/ubuntu/trading-bot/logs/* ./misc/LOGS-XX-MMM-YYYY/