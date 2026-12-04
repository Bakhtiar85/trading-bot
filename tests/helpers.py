from datetime import datetime, timedelta, timezone

from bot.structure import Candle

T0 = datetime(2026, 1, 5, tzinfo=timezone.utc)


def candle(i, o, h, l, c, start=T0):
    return Candle(start + timedelta(minutes=i), o, h, l, c)


def zigzag(points, steps=4, start=T0):
    """Candles whose closes walk linearly through `points` (`steps` candles per leg)."""
    closes = [points[0]]
    for a, b in zip(points, points[1:]):
        for s in range(1, steps + 1):
            closes.append(a + (b - a) * s / steps)
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        o = prev
        # wick only on the leading side so a turning point is a strict extreme
        if c >= o:
            out.append(candle(i, o, c + 0.1, o, c, start))
        else:
            out.append(candle(i, o, o, c - 0.1, c, start))
        prev = c
    return out


def mirror(candles, pivot=200.0):
    """Flip prices around `pivot` (turns a sell setup into a buy setup)."""
    return [Candle(c.time, pivot - c.open, pivot - c.low, pivot - c.high, pivot - c.close) for c in candles]


# 1m sell path used by strategies 2 and 3: up-trend, sweep of 102, then a sharp drop.
SELL_PATH = [100.5, 101.2, 100.8, 101.8, 101.3, 102.5, 99.0]


def sell_path_with_retrace(start):
    cs = zigzag(SELL_PATH, start=start)
    n = len(cs)
    cs.append(candle(n, 99.0, 101.0, 98.95, 100.9, start))  # returns into the bearish FVG
    return cs
