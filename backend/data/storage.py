"""Local storage for normalized bars (Parquet preferred, CSV accepted)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from backend.data.schema import normalize_bars


def save_bars(bars: pd.DataFrame, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".csv":
        bars.to_csv(path, index=False)
    else:
        bars.to_parquet(path, index=False)
    return path


def load_bars(path: str | Path) -> pd.DataFrame:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"price file not found: {path}")
    if path.suffix.lower() == ".csv":
        df = pd.read_csv(path)
    else:
        df = pd.read_parquet(path)
    return normalize_bars(df)


def load_series(path: str | Path) -> pd.Series:
    """Load a benchmark series (trading_date, close) -> Series indexed by date."""
    path = Path(path)
    df = pd.read_csv(path) if path.suffix.lower() == ".csv" else pd.read_parquet(path)
    if "trading_date" not in df.columns or "close" not in df.columns:
        raise ValueError("benchmark file needs columns trading_date, close")
    s = pd.Series(
        pd.to_numeric(df["close"], errors="coerce").to_numpy(),
        index=pd.to_datetime(df["trading_date"]).dt.tz_localize(None).dt.normalize(),
        name="close",
    )
    return s[~s.index.duplicated()].sort_index().dropna()
