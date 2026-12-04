import dataclasses

from bot.config import CONFIG_GUIDE, Config, DEFAULT


def test_guide_mentions_every_setting():
    missing = [f.name for f in dataclasses.fields(Config) if f"`{f.name}`" not in CONFIG_GUIDE]
    assert not missing, f"CONFIG_GUIDE does not explain: {missing}"


def test_defaults_sane():
    assert DEFAULT.initial_capital > 0
    assert DEFAULT.heartbeat_stale_seconds > DEFAULT.poll_seconds
