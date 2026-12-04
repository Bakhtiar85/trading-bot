from datetime import datetime, timezone

from bot.patterns import find_fvgs
from bot.risk import Direction
from bot.strategies import MarketData, s1, s2, s3
from bot.structure import Candle

from helpers import SELL_PATH, candle, mirror, sell_path_with_retrace, zigzag

UP = [100, 110, 104, 112, 107, 115, 109]
DOWN = [110, 100, 108, 98, 105, 95, 102]


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


# ---------------------------------------------------------------- Strategy 1
def s1_data(bias_up=True, rejection_ok=True):
    htf = zigzag(UP if bias_up else DOWN)
    zones = [z for z in find_fvgs(htf) if z.side == ("bullish" if bias_up else "bearish")]
    z = zones[-1]
    price = (z.low + z.high) / 2
    if bias_up:
        h1 = [candle(0, z.high + 1, z.high + 1.2, z.low, z.low + 0.5),   # bearish
              candle(1, z.low + 0.4, z.high + 1.5, z.low - 0.2, z.high + 1)]  # bullish engulfing
    else:
        h1 = [candle(0, z.low - 1, z.high, z.low - 1.2, z.high - 0.5),
              candle(1, z.high - 0.4, z.high + 0.2, z.low - 1.5, z.low - 1)]
    if not rejection_ok:
        h1 = [candle(0, 100, 101, 99.9, 100.8), candle(1, 100.8, 101.9, 100.7, 101.7)]
    m1 = zigzag([110, 100, 108, 98, 105, 95, 112]) if bias_up else mirror(zigzag([110, 100, 108, 98, 105, 95, 112]))
    return MarketData(
        now=utc(2026, 12, 1, 15, 0), price=price,
        candles={"1W": htf, "1D": htf, "4H": htf, "1H": h1, "1m": m1},
    ), z


def test_s1_buy_signal():
    data, _ = s1_data(True)
    sig = s1.evaluate(data)
    assert sig is not None and sig.direction is Direction.BUY and sig.strategy == "S1"
    assert sig.zone is not None and sig.zone.side == "bullish"


def test_s1_sell_signal():
    data, _ = s1_data(False)
    sig = s1.evaluate(data)
    assert sig is not None and sig.direction is Direction.SELL


def test_s1_needs_agreeing_bias():
    data, _ = s1_data(True)
    mixed = dict(data.candles, **{"4H": zigzag(DOWN)})
    assert s1.evaluate(MarketData(data.now, data.price, mixed)) is None


def test_s1_needs_rejection_candle():
    data, _ = s1_data(True, rejection_ok=False)
    assert s1.evaluate(data) is None


def test_s1_needs_price_inside_htf_fvg():
    data, z = s1_data(True)
    assert s1.evaluate(MarketData(data.now, z.high + 50, data.candles)) is None


def test_s1_needs_mss_on_low_timeframe():
    data, _ = s1_data(True)
    no_mss = dict(data.candles, **{"1m": zigzag([110, 100, 108, 98, 105, 95, 102])})
    assert s1.evaluate(MarketData(data.now, data.price, no_mss)) is None


# ---------------------------------------------------------------- Strategy 2
KEY = Candle(utc(2026, 12, 1, 7, 0), 100, 102, 98, 101)  # 02:00 NY (EST) key candle
S2_START = utc(2026, 12, 1, 8, 0)  # 03:00 NY, the hour after the key candle


def s2_data(sell=True, key=KEY, now=None):
    m1 = sell_path_with_retrace(S2_START)
    if not sell:
        m1 = mirror(m1)
        key = Candle(key.time, key.open, 200 - key.low, 200 - key.high, key.close)
    return MarketData(
        now=now or utc(2026, 12, 1, 8, 26), price=m1[-1].close,
        candles={"1H": [key], "1m": m1},
    )


def test_s2_sell_after_high_sweep():
    sig = s2.evaluate(s2_data(True))
    assert sig is not None and sig.direction is Direction.SELL and sig.strategy == "S2"
    assert sig.invalidation > 102  # the sweep extreme
    assert sig.zone.side == "bearish"


def test_s2_buy_after_low_sweep():
    sig = s2.evaluate(s2_data(False))
    assert sig is not None and sig.direction is Direction.BUY
    assert sig.invalidation < 98


def test_s2_ignores_non_key_candle():
    other = Candle(utc(2026, 12, 1, 8, 0), 100, 102, 98, 101)  # 03:00 NY is not a key candle
    d = s2_data(True)
    data = MarketData(d.now, d.price, {"1H": [other], "1m": d.candles["1m"]})
    assert s2.evaluate(data) is None


def test_s2_expires_after_setup_window():
    assert s2.evaluate(s2_data(True, now=utc(2026, 12, 1, 12, 30))) is None


def test_s2_needs_a_sweep():
    wide = Candle(KEY.time, 100, 110, 90, 101)  # nothing sweeps this range
    assert s2.evaluate(s2_data(True, key=wide)) is None


def test_s2_needs_price_back_in_zone():
    d = s2_data(True)
    m1 = list(d.candles["1m"])[:-1]  # drop the retrace candle
    data = MarketData(utc(2026, 12, 1, 8, 25), m1[-1].close, {"1H": d.candles["1H"], "1m": m1})
    assert s2.evaluate(data) is None


# ---------------------------------------------------------------- Strategy 3
S3_START = utc(2026, 12, 1, 7, 20)  # 02:20 NY, inside London


def s3_data(sell=True, now=None, sweep=True):
    asia = [Candle(utc(2026, 12, 1, 3, 0), 99, 102, 98, 100), Candle(utc(2026, 12, 1, 4, 0), 100, 101, 98.5, 99.5)]
    top = 102.6 if sweep else 101.0
    london = [Candle(utc(2026, 12, 1, 7, 0), 100, 100.5, 99.5, 100), Candle(S3_START, 100, top, 99.5, 100.5)]
    m1 = sell_path_with_retrace(S3_START)
    if not sell:
        asia = mirror(asia)
        london = mirror(london)
        m1 = mirror(m1)
    return MarketData(
        now=now or utc(2026, 12, 1, 7, 46), price=m1[-1].close,
        candles={"5m": asia + london, "1m": m1},
    )


def test_s3_sell_after_session_high_sweep():
    sig = s3.evaluate(s3_data(True))
    assert sig is not None and sig.direction is Direction.SELL and sig.strategy == "S3"
    assert sig.invalidation > 102


def test_s3_buy_after_session_low_sweep():
    sig = s3.evaluate(s3_data(False))
    assert sig is not None and sig.direction is Direction.BUY and sig.invalidation < 98


def test_s3_needs_sweep_of_previous_session():
    assert s3.evaluate(s3_data(True, sweep=False)) is None


def test_s3_no_signal_in_the_16_to_18_gap():
    assert s3.evaluate(s3_data(True, now=utc(2026, 12, 1, 22, 0))) is None


def test_s3_uses_15m_when_5m_missing():
    d = s3_data(True)
    data = MarketData(d.now, d.price, {"15m": d.candles["5m"], "1m": d.candles["1m"]})
    assert s3.evaluate(data) is not None
