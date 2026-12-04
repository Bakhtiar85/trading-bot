from bot.structure import daily_bias, find_swings, last_mss, trend

from helpers import zigzag

UP = [100, 110, 104, 112, 107, 115, 109]      # HH + HL
DOWN = [110, 100, 108, 98, 105, 95, 102]      # LL + LH


def test_trend_up_down_range():
    assert trend(zigzag(UP)) == "bullish"
    assert trend(zigzag(DOWN)) == "bearish"
    assert trend(zigzag([100, 110, 104, 108, 102, 109, 103])) == "range"


def test_swings_found():
    s = find_swings(zigzag(UP))
    assert [x.kind for x in s][:3] == ["low", "high", "low"] or len(s) >= 4


def test_bullish_mss_needs_body_close_above_last_lower_high():
    # downtrend: LH levels 108 then 105, last trough 95. Break up through 105.
    candles = zigzag([110, 100, 108, 98, 105, 95, 112])
    m = last_mss(candles)
    assert m is not None and m.direction == "bullish" and abs(m.level - 105.0) < 0.2


def test_wick_above_level_does_not_make_mss():
    candles = zigzag([110, 100, 108, 98, 105, 95, 102])
    # add a candle whose wick spikes above 105 but closes below it
    from helpers import candle
    last = candles[-1]
    candles.append(candle(len(candles), last.close, 106.5, 101.0, 103.0))
    candles.append(candle(len(candles), 103.0, 103.5, 101.5, 102.0))
    assert last_mss(candles) is None


def test_bearish_mss_in_uptrend():
    candles = zigzag([100, 110, 104, 112, 107, 115, 100])
    m = last_mss(candles)
    assert m is not None and m.direction == "bearish" and abs(m.level - 107.0) < 0.2


def test_daily_bias_requires_all_three_to_agree():
    up, down = zigzag(UP), zigzag(DOWN)
    assert daily_bias(up, up, up) == "bullish"
    assert daily_bias(down, down, down) == "bearish"
    assert daily_bias(up, up, down) is None
    # lower timeframes are not even an input: they cannot override the bias
