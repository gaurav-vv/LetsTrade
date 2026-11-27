"""Data provider adapters.

Every provider returns bars in the normalized schema (backend.data.schema).
Provider-specific code must never leak into features, strategies or the backtester.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date

import pandas as pd


class DataProvider(ABC):
    name: str = "base"

    @abstractmethod
    def fetch_daily(self, symbols: list[str], start: date, end: date) -> pd.DataFrame:
        """Return normalized daily bars for symbols with start <= trading_date <= end."""
