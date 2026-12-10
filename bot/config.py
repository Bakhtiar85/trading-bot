"""Central configuration: every setting of the bot lives here, and only here.

Every value comes from LOGIC.docx unless marked ASSUMPTION. Assumptions cover points
the document leaves open; they are the numbers to confirm with the trader.
The guide at the end of this file explains each setting in plain language
(run `python -m bot.config` to print it).

Not in this file: the Binance keys and the dashboard password (they are secrets,
so they live in `.env`) and the `--orders` switch (a command-line option).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    # --- Instrument and capital ------------------------------------------
    symbol: str = "XAUUSDT"  # Binance gold perpetual
    initial_capital: float = 50.0  # USD the money rules are based on
    contract_size: float = 100.0  # ASSUMPTION: oz of gold per 1.00 lot

    # --- Time (all session logic runs in New York time, DST handled) -----
    timezone: str = "America/New_York"
    day_start_hour: int = 18  # trading day starts 18:00 NY
    no_trade_start_hour: int = 16  # no new trades 16:00-18:00 NY
    no_trade_end_hour: int = 18
    # Session liquidity windows (NY hour, start inclusive / end exclusive)
    asia_start: int = 18
    london_start: int = 2
    newyork_start: int = 8
    newyork_end: int = 16
    # Key candles for strategy 2 (hour of the 1H candle's open, NY time)
    key_candle_hours: tuple[int, ...] = (2, 9, 13)

    # --- Money management -------------------------------------------------
    tp_pct_options: tuple[float, ...] = (5.0, 10.0)  # take profit, % of balance
    rr_options: tuple[float, ...] = (2.0, 3.0)  # stop loss = take profit / RR
    default_tp_pct: float = 5.0  # ASSUMPTION: only used when no TP% is given directly
    daily_loss_limit_pct: float = 10.0  # of balance at day start (ASSUMPTION: start-of-day)
    max_trades_per_day: int = 10
    max_open_trades: int = 1
    weekend_guard: bool = True  # live gold is closed Fri 17:00 -> Sun 18:00 NY; the demo is not (ASSUMPTION: copy live)
    weekend_close_hour: int = 17  # Friday hour (NY) when the live market closes
    weekend_flat_minutes: int = 10  # close open trades this many minutes before that
    taker_fee_pct: float = 0.04  # exchange fee per side, % of position value (read from the demo account: taker 0.04%, maker 0%)
    max_fee_share_pct: float = 30.0  # skip a setup if round-trip fees exceed this % of its planned loss; 0 = off

    # --- Lot size ---------------------------------------------------------
    fixed_lot: float = 0.001  # 0.1 oz, sized for a $50 capital (0.01 = 1 oz suits $500)
    fixed_lot_max_balance: float = 250.0  # <= this: fixed. Above: human override only.

    # --- Pattern detection (the document gives no numbers: ASSUMPTIONS) ---
    swing_left: int = 2
    swing_right: int = 2
    displacement_body_mult: float = 2.0  # body >= 2x average body
    displacement_min_body_ratio: float = 0.65  # body / range
    displacement_lookback: int = 14
    doji_max_body_ratio: float = 0.10  # body / range

    # --- Strategy timing (ASSUMPTIONS) -----------------------------------
    mss_max_age: int = 10  # an MSS counts only if it happened within this many latest candles
    htf_fvg_lookback: int = 30  # strategy 1: only gaps among the latest N daily/4H candles
    mss_confirm_window: int = 5  # strategy 1: FVG/IFVG/Breaker must be within N candles of the MSS
    setup_valid_hours: int = 3  # strategy 2: hours a swept key candle stays tradable

    # --- Running the bot --------------------------------------------------
    poll_seconds: int = 15  # how often the bot looks at the market
    heartbeat_stale_seconds: int = 90  # dashboard says "NOT responding" after this
    chart_candles: int = 90  # 1m candles saved with each trade for its chart


DEFAULT = Config()


CONFIG_GUIDE = r"""
# Bot settings guide

All settings live in `bot/config.py`. Change a number there, then restart the bot. Nothing else needs editing.
"ASSUMPTION" means LOGIC.docx did not give the number, so it is a best guess to confirm with the trader.

**Where it all connects**

```
market data (Binance) --> strategies 1, 2, 3 --> a setup with a "must stay beyond" level
                                    |
                                    v
        money rules: pick 5% or 10% take profit and 1:2 or 1:3 RR so the stop fits
                                    |
                                    v
   daily guard: one trade at a time, 10/day, 10% daily loss, no-trade window --> order
```

## 1. Instrument and capital

| Setting | Default | What it does | Depends on / affects |
|---|---|---|---|
| `symbol` | `XAUUSDT` | The Binance contract the bot trades (gold perpetual). | The Binance account must have accepted the TradFi-Perps agreement. Everything below assumes gold. |
| `initial_capital` | `50` | The capital in USD that every money rule is calculated from. It is a number you choose, not read from Binance. The bot's balance is this number plus the profit or loss of its closed trades. | Drives take profit, stop loss, the daily loss limit and the lot rule (all below). If you change it, the daily loss limit is re-based when the bot restarts. See "Worked example" at the bottom. |
| `contract_size` | `100` | Ounces of gold in 1.00 lot. This is how a lot becomes a real quantity (0.01 lot = 1 oz). | Converts money into price distance. Leave it at 100 for gold. |

## 2. Time

All times are New York time. Summer and winter time changes are handled automatically.

| Setting | Default | What it does | Depends on / affects |
|---|---|---|---|
| `timezone` | `America/New_York` | The clock every rule below uses. | All sessions, the day start, the no-trade window and key candles. |
| `day_start_hour` | `18` | A new trading day starts at 18:00. Daily counters (trades today, daily loss) reset then. | `max_trades_per_day`, `daily_loss_limit_pct`. |
| `no_trade_start_hour` / `no_trade_end_hour` | `16` / `18` | No new trades from 16:00 to 18:00. A trade that is already open is left alone. | Daily guard. |
| `asia_start` | `18` | The Asia session runs from 18:00 until `london_start` (overnight). | Strategy 3 (the range that London must sweep). |
| `london_start` | `2` | London session starts at 02:00. | Strategy 3. Also ends the Asia session. |
| `newyork_start` | `8` | New York session starts at 08:00. | Strategy 3. Also ends the London session. |
| `newyork_end` | `16` | New York session ends at 16:00. | Strategy 3. |
| `key_candle_hours` | `2, 9, 13` | The 1-hour candles that open at 02:00, 09:00 and 13:00. | Strategy 2 (the candle whose high or low must be swept). |

## 3. Money management

| Setting | Default | What it does | Depends on / affects |
|---|---|---|---|
| `tp_pct_options` | `5, 10` | Take profit is 5% or 10% of the balance. The bot tries 5% first and uses 10% only when the stop needs more room. | `initial_capital`. Take profit in dollars = balance x this %. |
| `rr_options` | `2, 3` | Risk to reward 1:2 or 1:3. Stop loss = take profit / RR. The bot tries 1:3 first, then 1:2. The stop must sit beyond the setup's structure level (the sweep extreme or the MSS swing). If neither fits, the trade is skipped ("no proper RR"). | `tp_pct_options`, `fixed_lot`, `contract_size`. ASSUMPTION: the choice between 1:2 and 1:3 is made from the setup. |
| `default_tp_pct` | `5` | Take profit % used only when a plan is built without choosing one. In normal running the bot tries `tp_pct_options` instead, so this rarely matters. | `tp_pct_options`. |
| `daily_loss_limit_pct` | `10` | If the day's loss, counting an open trade's floating loss, reaches this % of the balance at the start of the day (18:00), the bot closes everything and stops until the next day. ASSUMPTION: measured from the start of the day. | `initial_capital`, `day_start_hour`. |
| `max_trades_per_day` | `10` | At most this many trades per trading day. | `day_start_hour`. |
| `weekend_guard` | `True` | Live Binance gold is closed from Friday 17:00 to Sunday 18:00 New York time, but the demo keeps trading. With this on, the bot opens nothing in that window and closes any open trade just before it, so demo results match what live could do. ASSUMPTION: not a rule from the trader's document. | `weekend_close_hour`, `weekend_flat_minutes`, `day_start_hour`. |
| `weekend_close_hour` | `17` | Friday hour (NY time) when the live market closes. | `weekend_guard`. |
| `weekend_flat_minutes` | `10` | Open trades are closed this many minutes before the Friday close, so nothing is held over the weekend. | `weekend_guard`. |
| `taker_fee_pct` | `0.04` | Exchange fee per side, as % of the position value. Entry and exit are market orders, so a trade pays it twice. Read from the Binance demo account (taker 0.04%, maker 0%); recheck if the exchange changes its promotion. | `max_fee_share_pct`, `fixed_lot`. |
| `max_fee_share_pct` | `30` | Fee guard. If a trade's round-trip fees would be more than this % of its planned loss, the setup is skipped, or the bot tries the wider 10% / 1:2 combination. 0 turns it off. Added because with a small stop, fees alone were eating the account. | `taker_fee_pct`, `tp_pct_options`, `rr_options`. |
| `max_open_trades` | `1` | Never more than one trade open at once. | Daily guard. |

## 4. Lot size

| Setting | Default | What it does | Depends on / affects |
|---|---|---|---|
| `fixed_lot` | `0.001` | The lot (0.01 lot = 1 oz of gold, so 0.001 = 0.1 oz, sized for a $50 capital). Accounts up to `fixed_lot_max_balance` always use it. Above that limit a human may choose another lot, otherwise it still uses `fixed_lot` (choosing a lot is not built into the bot yet, so for now it always uses `fixed_lot`). | `contract_size`, `initial_capital`. **Important:** with a small capital, 1 oz makes the dollar limits too small to fit a normal gold stop (about $15 to $25 of price move) and the bot skips nearly every setup. A small capital needs a smaller `fixed_lot`. |
| `fixed_lot_max_balance` | `250` | Balances up to this amount: lot is fixed, nobody changes it. | `fixed_lot`. |

## 5. Pattern detection

LOGIC.docx describes these patterns in words but gives no numbers, so every number here is an ASSUMPTION.

| Setting | Default | What it does | Depends on / affects |
|---|---|---|---|
| `swing_left` / `swing_right` | `2` / `2` | A swing high or low is a candle higher or lower than the 2 candles on each side. Swings give the trend (higher highs and lows, or lower), the MSS and the daily bias. | Strategy 1 bias, all MSS checks. More candles means fewer, bigger swings. |
| `displacement_body_mult` | `2.0` | A displacement candle has a body at least 2x the recent average body. | Strategies 2 and 3, order blocks and breakers. |
| `displacement_min_body_ratio` | `0.65` | ...and the body is at least 65% of the candle's full range (small wicks). | Same as above. |
| `displacement_lookback` | `14` | The average body is measured over the last 14 candles. | Same as above. |
| `doji_max_body_ratio` | `0.10` | A doji is a candle whose body is at most 10% of its range. | Strategy 1 (1H rejection candle). |

## 6. Strategy timing

| Setting | Default | What it does | Depends on / affects |
|---|---|---|---|
| `mss_max_age` | `10` | A Market Structure Shift only counts if it happened within the latest 10 candles. | Strategy 1. Older shifts are ignored. |
| `htf_fvg_lookback` | `30` | Strategy 1 only looks for gaps among the latest 30 daily and 4H candles. | Strategy 1. |
| `mss_confirm_window` | `5` | The FVG, IFVG or Breaker that confirms the MSS must be within 5 candles of it. | Strategy 1. |
| `setup_valid_hours` | `3` | After a key candle is swept, strategy 2 may enter for 3 more hours. | Strategy 2, `key_candle_hours`. |

## 7. Running the bot

| Setting | Default | What it does | Depends on / affects |
|---|---|---|---|
| `poll_seconds` | `15` | The bot checks the market every 15 seconds. | `heartbeat_stale_seconds` (keep it well below). |
| `heartbeat_stale_seconds` | `90` | If the bot has not reported for this long, the dashboard shows "NOT responding" and the health address returns an error. | `poll_seconds`. |
| `chart_candles` | `90` | How many 1-minute candles are saved with each trade for its chart on the dashboard. | Dashboard trade chart. |

## What is NOT in this file

- **Binance keys and dashboard password:** secrets, so they are in `.env`.
- **Real orders:** the bot sends orders to the Binance demo only when started with `--orders`. Without it, it only watches and logs.
- **The strategies' rules** (what counts as a sweep, an MSS, a retrace) are in the strategy code, because they are logic, not numbers.

## Worked example: capital 500 vs 10

A typical gold setup needs a stop about $17 away.

| `initial_capital` | `fixed_lot` | Result |
|---|---|---|
| 500 | 0.01 (1 oz) | Trade. 10% target = $50, stop at 1:2 = $25. Both fit a normal gold move. |
| 10 | 0.01 (1 oz) | **Skipped.** The 1:2 stop would be only $0.50, far too tight. |
| 10 | 0.0001 (0.01 oz) | Trade. Target $0.50, stop $0.25, the same price distances as the 500 case. |

The rule of thumb: the lot should scale with the capital, so the dollar limits keep matching real gold price moves.
"""


if __name__ == "__main__":
    print(CONFIG_GUIDE)
