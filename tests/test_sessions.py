from datetime import datetime, timezone

from bot.sessions import (
    Session, current_session, in_no_trade_window, is_key_candle_open,
    previous_session, to_ny, trading_day_key, trading_day_start,
)


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_dst_summer_and_winter_both_map_to_ny_8am():
    summer = current_session(utc(2026, 7, 1, 12, 0))  # EDT = UTC-4
    winter = current_session(utc(2026, 12, 1, 13, 0))  # EST = UTC-5
    assert summer.session is Session.NEWYORK and to_ny(utc(2026, 7, 1, 12)).hour == 8
    assert winter.session is Session.NEWYORK and to_ny(utc(2026, 12, 1, 13)).hour == 8


def test_session_boundaries():
    assert current_session(utc(2026, 12, 1, 7, 0)).session is Session.LONDON  # 02:00 NY
    assert current_session(utc(2026, 12, 1, 12, 59)).session is Session.LONDON  # 07:59 NY
    assert current_session(utc(2026, 12, 1, 20, 59)).session is Session.NEWYORK  # 15:59 NY
    assert current_session(utc(2026, 12, 1, 23, 0)).session is Session.ASIA  # 18:00 NY
    assert current_session(utc(2026, 12, 2, 1, 30)).session is Session.ASIA  # 20:30 NY
    assert current_session(utc(2026, 12, 2, 5, 0)).session is Session.ASIA  # 00:00 NY


def test_gap_has_no_session_and_is_no_trade():
    t = utc(2026, 12, 1, 22, 0)  # 17:00 NY
    assert current_session(t) is None
    assert in_no_trade_window(t)
    assert not in_no_trade_window(utc(2026, 12, 1, 23, 0))  # 18:00 NY
    assert in_no_trade_window(utc(2026, 12, 1, 21, 0))  # 16:00 NY


def test_trading_day_starts_18_ny():
    assert trading_day_start(utc(2026, 12, 2, 17, 0)).strftime("%Y-%m-%d %H") == "2026-12-01 18"
    assert trading_day_key(utc(2026, 12, 2, 23, 30)) != trading_day_key(utc(2026, 12, 2, 17, 0))
    assert trading_day_key(utc(2026, 12, 2, 22, 59)) == trading_day_key(utc(2026, 12, 2, 17, 0))


def test_previous_session():
    london = current_session(utc(2026, 12, 1, 9, 0))  # 04:00 NY
    prev = previous_session(london)
    assert prev.session is Session.ASIA
    assert (prev.start.day, prev.start.hour, prev.end.day, prev.end.hour) == (30, 18, 1, 2)
    ny = previous_session(current_session(utc(2026, 12, 1, 15, 0)))  # 10:00 NY
    assert ny.session is Session.LONDON and (ny.start.hour, ny.end.hour) == (2, 8)
    asia = previous_session(current_session(utc(2026, 12, 2, 1, 0)))  # 20:00 NY
    assert asia.session is Session.NEWYORK and (asia.start.hour, asia.end.hour) == (8, 16)


def test_key_candles_follow_ny_time_in_summer_and_winter():
    assert is_key_candle_open(utc(2026, 7, 1, 6, 0))  # 02:00 EDT
    assert is_key_candle_open(utc(2026, 12, 1, 7, 0))  # 02:00 EST
    assert is_key_candle_open(utc(2026, 12, 1, 14, 0))  # 09:00 EST
    assert is_key_candle_open(utc(2026, 12, 1, 18, 0))  # 13:00 EST
    assert not is_key_candle_open(utc(2026, 12, 1, 8, 0))  # 03:00 EST


def test_weekend_window_matches_live_gold_schedule():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from bot.sessions import weekend_closed, weekend_flatten_due
    ny = ZoneInfo("America/New_York")
    t = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=ny)  # 11 Dec 2026 is a Friday
    assert not weekend_flatten_due(t(11, 16, 40))   # Friday, market still open
    assert weekend_flatten_due(t(11, 16, 50))        # 10 min before the close: flatten
    assert not weekend_closed(t(11, 16, 59)) and weekend_closed(t(11, 17))
    assert weekend_closed(t(12, 12)) and weekend_closed(t(13, 17, 59))   # Saturday, Sunday before 18:00
    assert not weekend_closed(t(13, 18)) and not weekend_flatten_due(t(14, 9))  # Sunday 18:00 open, Monday normal
