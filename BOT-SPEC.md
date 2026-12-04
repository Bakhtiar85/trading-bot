# BTCUSD Automated Trading Bot: Specification

Source: `LOGIC.docx`. This restates the document's rules in a structured form. Anything the document did not say, or where it contradicted itself, is marked **[OPEN]** and collected in Section 9 for confirmation.

---

## 1. Scope

| Item | Value |
|---|---|
| Instrument | **BTCUSD only** (no other pairs) |
| Platform | MetaTrader 5 (MT5) |
| Execution | Fully automatic: entries, exits and trade closing |
| Strategies | 3 independent entry strategies (Sections 4–6) |
| Direction | Buy and sell |

## 2. Time and Sessions

- MT5 server time must be **UTC-4 in summer** and **UTC-5 in winter** (New York time). All times below are in this server time.
- **[OPEN]** Does the bot need to handle the daylight-saving switch itself, or will the MT5 broker server already do it?

**Liquidity sessions** (used by Strategy 3):

| Session | Time |
|---|---|
| Asia / overnight | 18:00 – 02:00 |
| London | 02:00 – 08:00 |
| New York | 08:00 – 16:00 |

16:00–18:00 belongs to no session. **[OPEN]**

**Key candles** (used by Strategy 2), all 1-hour candles:

| Name | Candle |
|---|---|
| London open | 02:00 |
| New York open | 09:00 |
| New York close | 13:00 |

## 3. Glossary (definitions the bot must detect)

| Term | Meaning |
|---|---|
| **MSS** (Market Structure Shift) | Price closes beyond the last swing point against the current trend. In a downtrend it closes above the previous Lower High. In an uptrend it closes below the previous Higher Low. |
| **Displacement** | A fast, strong, one-sided move that covers distance quickly and leaves imbalances (FVGs). |
| **FVG** (Fair Value Gap) | A three-candle pattern showing an imbalance left by fast price movement. |
| **IFVG** (Inverse FVG) | An FVG that failed, because price broke through and closed beyond it. It then flips role (support becomes resistance, or the reverse). |
| **Order Block (OB)** | The candle zone before a strong move. Needed to define a Breaker Block. |
| **Breaker Block (BB)** | An Order Block that was broken by a fast move in the opposite direction. It then acts as a flipped zone. |
| **CISD** (Change in State of Delivery) | Named as a confirmation but **not defined** in the document. **[OPEN]** |
| **Liquidity sweep** | Price trades beyond a prior high or low, taking out the orders resting there. |
| **Rejection candle** | A Doji, Bullish Engulfing or Bearish Engulfing candle (used in Strategy 1). |

> The document's text for the uptrend MSS is garbled. The wording above is the standard reading. **[OPEN]** Please confirm.

---

## 4. Strategy 1: Daily Bias + FVG Entry

**Primary timeframe:** 1H, with entries refined on 3m or 1m.

### 4.1 Step 1: Daily bias
| Condition | Bias |
|---|---|
| 1W, 1D and 4H trends are **all bullish** | **Bullish (buy only)** |
| 1W, 1D and 4H trends are **all bearish** | **Bearish (sell only)** |
| Anything else | No trade |

The document does not say how "trend" is determined on each timeframe. **[OPEN]**

### 4.2 Step 2: Setup context (any of these makes the strategy applicable)
- Market sweeps the Weekly High or Weekly Low
- Market sweeps the Daily High or Daily Low
- Market sweeps the High or Low of a 4H candle
- Market enters a Daily FVG
- Market enters a 4H FVG

> The document has an unfinished sentence: "One more thing add in this: If market sweep…". **[OPEN]** What was meant to follow?

### 4.3 Step 3: Entry sequence (all must happen in order)
1. Identify an FVG on **1D or 4H**, in the direction of the bias.
2. Price **enters** that FVG.
3. On **1H**, wait for a **rejection candle** (Doji, Bullish Engulfing or Bearish Engulfing).
4. On **3m or 1m**, wait for a valid **MSS**.
5. Alongside the MSS, require **at least one** of: FVG, IFVG, Breaker Block or CISD.
6. When steps 4 and 5 are both met, **execute the entry**.

---

## 5. Strategy 2: Key-Candle Liquidity Sweep

**Timeframes:** 1H for the trigger, 1m for the entry.

### 5.1 Trigger
- The **next 1H candle** after a key candle (02:00, 09:00 or 13:00) **sweeps the high or low** of that key candle.
- Example: the 03:00–04:00 candle sweeps the high or low of the 02:00 candle.

### 5.2 Entry (on 1m)
1. Wait for a valid **MSS**.
2. The MSS must come with an **FVG** or **IFVG** (or a **CISD**, or a **Breaker Block** formed before the MSS), and, per the document, a **displacement** in the reversal direction.
3. After the MSS, when price **returns to that FVG/IFVG zone**, execute the entry.

### 5.3 Reward filter
- The trade must offer **1:2 or 1:3** risk-to-reward. If neither can be formed, **skip the trade** and wait for the next opportunity.

### 5.4 Frequency
- Repeat every day for the three key candles.

---

## 6. Strategy 3: Session Liquidity Sweep

**Timeframes:** 15m or 5m for context, 1m for the entry.

### 6.1 Trigger
- A new session **sweeps the liquidity (high or low) of the previous session**. Examples: London sweeping the 18:00–02:00 range, or New York sweeping the 02:00–08:00 range.
- The same rule applies to every session transition.

### 6.2 Entry
1. After the sweep, on 1m, wait for a **displacement**, **FVG** or **IFVG**.
2. When price **returns to that area**, execute the entry.

### 6.3 Targets
- Risk-to-reward **1:2 or 1:3**.
- When 1:2 or 1:3 is reached, **close the trade automatically in profit**.

---

## 7. Trade Management (applies to all strategies)

### 7.1 Position risk (stop loss)
| Account size | Risk per trade (as written) |
|---|---|
| $25 – $250 | 0.05% |
| $300 – $10,000 | 0.03% |

**[OPEN]** The document's own examples don't match these percentages:
- "Account $50, risk $2.50" is **5%** of the account, not 0.05%. 0.05% of $50 is $0.025.
- "Account $500, close the trade when the account reaches $485" is a **3%** loss, not 0.03%.

Is the real figure **5% and 3%**, or **0.05% and 0.03%**? This must be decided, because it is the biggest single risk setting in the bot.

Gaps: no rule for $250–$300 or above $10,000. **[OPEN]**

Where the stop loss is placed (for example beyond the MSS swing or beyond the FVG) is **not specified**. **[OPEN]**

### 7.2 Early exit in loss
- If a **reversal / MSS appears on the 3-minute timeframe** against the trade, **close the trade at a loss** immediately. Otherwise the trade runs to its stop loss.

### 7.3 Take profit
| Target | Value (as written) |
|---|---|
| Take profit | 0.10% **or** 0.15% of the current account size |

**[OPEN]**
- The examples ($50 → $5 or $7.50) mean **10% and 15%**, not 0.10% and 0.15%. Please confirm which is meant.
- What decides whether a trade uses 0.10% or 0.15%? Is it chosen by the 1:2 / 1:3 RR, or by something else?

### 7.4 Early exit in profit (before take profit is hit)
Close the trade in profit if either:
1. A reversal / MSS appears on the **30-second** timeframe.
2. A **major liquidity sweep on the 15-minute** timeframe is followed by a reversal / MSS on the **15-second** timeframe.

If no reversal or structure shift appears on timeframes of 15 seconds or smaller, **do not close** the trade. Let it run to Take Profit.

### 7.5 Lot size
| Account size | Rule |
|---|---|
| **$20 – $250** | **Fixed 0.01 lot.** Nobody, human or bot, changes it. |
| **Above $250** | **Manually customizable by a human only.** The bot never raises or lowers lot size itself. If no human has set a value, the bot trades **0.01 lot**. |

---

## 8. Summary Matrix

| | Strategy 1 | Strategy 2 | Strategy 3 |
|---|---|---|---|
| Context | 1W/1D/4H bias + sweep or FVG | Key 1H candle swept | Previous session swept |
| Trigger timeframe | 1H rejection candle | 1H | 15m / 5m |
| Entry timeframe | 3m / 1m MSS + confirmation | 1m MSS + FVG/IFVG | 1m displacement / FVG / IFVG |
| Entry point | On MSS with confirmation | Retrace into FVG/IFVG | Retrace into zone |
| RR filter | Not stated | 1:2 or 1:3 | 1:2 or 1:3 |
| Runs | When conditions occur | Daily at 02:00, 09:00 and 13:00 | At every session change |

---

## 9. Open Questions for the Author

**Risk and money (highest priority)**
1. Is risk per trade **0.05% / 0.03%**, or **5% / 3%** (what the examples show)?
2. Is take profit **0.10% / 0.15%**, or **10% / 15%** (what the examples show)?
3. What rule covers account sizes $250–$300 and above $10,000?
4. Where is the stop loss placed on each strategy?
5. What decides 0.10% vs 0.15% take profit, and how does that relate to the 1:2 / 1:3 RR?

**Strategy rules**
6. How is the trend defined on 1W, 1D and 4H (swing structure, moving average, something else)?
7. What is the unfinished "One more thing add in this: If market sweep…" in Strategy 1?
8. What is **CISD** exactly?
9. How big a move counts as **displacement**? What counts as a "major" 15m liquidity sweep?
10. Is the Strategy 1 RR also 1:2 / 1:3, as in Strategies 2 and 3?

**Operation**
11. If two strategies signal at once, or while a trade is open, may the bot hold several trades, or only one at a time?
12. May the bot trade outside the listed sessions, and what happens in the 16:00–18:00 gap?
13. Should the bot handle the summer/winter time change itself?
14. Any daily loss limit, maximum number of trades per day, or news/weekend filter?
15. The title of the repo mentions Binance, but the spec says MT5. Which platform should the bot connect to?
