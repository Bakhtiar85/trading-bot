import pytest

from bot.config import DEFAULT


@pytest.fixture(autouse=True)
def _tests_use_500_capital_case():
    """The tests' maths assumes capital 500 and 0.01 lot, whatever the live defaults in config.py are."""
    old = (DEFAULT.initial_capital, DEFAULT.fixed_lot)
    object.__setattr__(DEFAULT, "initial_capital", 500.0)
    object.__setattr__(DEFAULT, "fixed_lot", 0.01)
    yield
    object.__setattr__(DEFAULT, "initial_capital", old[0])
    object.__setattr__(DEFAULT, "fixed_lot", old[1])
