from . import s1, s2, s3
from .base import MarketData, Signal

# Evaluation order. Only one trade can be open, so the first valid signal wins.
ALL = (s1, s2, s3)

__all__ = ["ALL", "MarketData", "Signal", "s1", "s2", "s3"]
