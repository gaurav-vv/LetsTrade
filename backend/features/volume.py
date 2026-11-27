from __future__ import annotations

import pandas as pd


def volume_ratio(volume: pd.Series, n: int = 20) -> pd.Series:
    """Today's volume / average of the PREVIOUS n days (today excluded from the baseline)."""
    baseline = volume.shift(1).rolling(n, min_periods=n).mean()
    return volume / baseline


def avg_turnover(close: pd.Series, volume: pd.Series, n: int = 20) -> pd.Series:
    """Average traded value (Rs) over the last n days, including today."""
    return (close * volume).rolling(n, min_periods=n).mean()
