import pytest

from bot.config import DEFAULT


@pytest.fixture(autouse=True)
def _tests_use_500_capital_case():
    """The tests' maths assumes capital 500 and 0.01 lot, whatever the live defaults in config.py are."""
    old = (DEFAULT.initial_capital, DEFAULT.fixed_lot, DEFAULT.max_fee_share_pct)
    object.__setattr__(DEFAULT, "initial_capital", 500.0)
    object.__setattr__(DEFAULT, "fixed_lot", 0.01)
    object.__setattr__(DEFAULT, "max_fee_share_pct", 0.0)  # fee guard has its own tests
    yield
    object.__setattr__(DEFAULT, "initial_capital", old[0])
    object.__setattr__(DEFAULT, "fixed_lot", old[1])
    object.__setattr__(DEFAULT, "max_fee_share_pct", old[2])
