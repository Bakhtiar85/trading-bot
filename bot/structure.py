"""Market structure: swings, trend (HH/HL vs LL/LH), MSS and multi-timeframe bias.

Everything uses candle BODY CLOSES to confirm a break, never wicks (per the doc).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Sequence

from .config import Config, DEFAULT


@dataclass(frozen=True)
class Candle:
    time: datetime
    open: float
    high: float
    low: float
    close: float

    @property
    def body(self) -> float:
        return abs(self.close - self.open)

    @property
    def range(self) -> float:
        return self.high - self.low

    @property
    def bullish(self) -> bool:
        return self.close > self.open

    @property
    def bearish(self) -> bool:
        return self.close < self.open


Trend = Literal["bullish", "bearish", "range"]


@dataclass(frozen=True)
class Swing:
    index: int
    kind: Literal["high", "low"]
    price: float


@dataclass(frozen=True)
class MSS:
    direction: Literal["bullish", "bearish"]
    index: int  # candle whose body close broke the level
    level: float  # the swing level that was broken


def find_swings(candles: Sequence[Candle], left: int = 2, right: int = 2) -> list[Swing]:
    """Fractal swings. A swing at i needs `right` later candles to be confirmed."""
    out: list[Swing] = []
    for i in range(left, len(candles) - right):
        window = candles[i - left : i + right + 1]
        c = candles[i]
        if all(c.high > w.high for w in window if w is not c):
            out.append(Swing(i, "high", c.high))
        if all(c.low < w.low for w in window if w is not c):
            out.append(Swing(i, "low", c.low))
    return out


def trend_from_swings(swings: Sequence[Swing]) -> Trend:
    """Bullish = HH and HL; bearish = LL and LH; otherwise range."""
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return "range"
    hh = highs[-1].price > highs[-2].price
    hl = lows[-1].price > lows[-2].price
    ll = lows[-1].price < lows[-2].price
    lh = highs[-1].price < highs[-2].price
    if hh and hl:
        return "bullish"
    if ll and lh:
        return "bearish"
    return "range"


def trend(candles: Sequence[Candle], cfg: Config = DEFAULT) -> Trend:
    return trend_from_swings(find_swings(candles, cfg.swing_left, cfg.swing_right))


def last_mss(candles: Sequence[Candle], max_age: int | None = None, cfg: Config = DEFAULT) -> MSS | None:
    """Most recent Market Structure Shift within the last `max_age` candles (default: cfg.mss_max_age).

    Bullish MSS: in a downtrend, a candle BODY closes above the last Lower High.
    Bearish MSS: in an uptrend, a candle BODY closes below the last Higher Low.
    Only the first close beyond the level counts.
    """
    max_age = cfg.mss_max_age if max_age is None else max_age
    swings = find_swings(candles, cfg.swing_left, cfg.swing_right)
    n = len(candles)
    for j in range(n - 1, max(n - 1 - max_age, 0), -1):
        # swings confirmed before candle j (their right-side candles all precede j)
        known = [s for s in swings if s.index + cfg.swing_right < j]
        t = trend_from_swings(known)
        if t == "bearish":
            highs = [s for s in known if s.kind == "high"]
            level = highs[-1].price
            if candles[j].close > level and candles[j - 1].close <= level:
                return MSS("bullish", j, level)
        elif t == "bullish":
            lows = [s for s in known if s.kind == "low"]
            level = lows[-1].price
            if candles[j].close < level and candles[j - 1].close >= level:
                return MSS("bearish", j, level)
    return None


def daily_bias(
    weekly: Sequence[Candle],
    daily: Sequence[Candle],
    h4: Sequence[Candle],
    cfg: Config = DEFAULT,
) -> Literal["bullish", "bearish"] | None:
    """Bias only when 1W, 1D and 4H all agree. Lower timeframes never override."""
    trends = {trend(weekly, cfg), trend(daily, cfg), trend(h4, cfg)}
    if trends == {"bullish"}:
        return "bullish"
    if trends == {"bearish"}:
        return "bearish"
    return None
