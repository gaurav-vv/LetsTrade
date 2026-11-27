"""Generic CSV provider: one file with columns symbol, trading_date, open, high, low, close, volume."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from backend.data.providers import DataProvider
from backend.data.schema import normalize_bars


class CSVProvider(DataProvider):
    name = "csv"

    def __init__(self, path: str | Path, column_map: dict[str, str] | None = None):
        self.path = Path(path)
        self.column_map = column_map or {}

    def fetch_daily(self, symbols: list[str] | None, start: date | None, end: date | None) -> pd.DataFrame:
        df = pd.read_csv(self.path).rename(columns=self.column_map)
        bars = normalize_bars(df, source=f"csv:{self.path.name}")
        if symbols:
            bars = bars[bars["symbol"].isin([s.upper() for s in symbols])]
        if start:
            bars = bars[bars["trading_date"] >= pd.Timestamp(start)]
        if end:
            bars = bars[bars["trading_date"] <= pd.Timestamp(end)]
        return bars.reset_index(drop=True)
