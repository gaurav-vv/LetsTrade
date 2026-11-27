"""Market regime detector (causal, per date).

Two axes, both computed from the equal-weight market index of the universe (or any
index series): trend (index vs its 200-day EMA) and volatility (20-day realized vol
vs its trailing 1-year median). Four regimes: up_calm, up_volatile, down_calm,
down_volatile. 'unknown' during warm-up.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

REGIMES = ["up_calm", "up_volatile", "down_calm", "down_volatile"]


def market_regimes(features: pd.DataFrame) -> pd.DataFrame:
    daily = features.groupby("trading_date").agg(
        ret=("market_ret_1d", "first"),
        breadth=("breadth_above_200", "first"),
        uptrend=("market_uptrend", "first"),
    ).sort_index()
    daily["index"] = (1 + daily["ret"].fillna(0)).cumprod() * 100
    vol = daily["ret"].rolling(20, min_periods=20).std() * np.sqrt(252)
    vol_med = vol.rolling(250, min_periods=120).median()
    daily["volatility"] = vol
    daily["high_vol"] = (vol > vol_med).astype("float64").where(vol_med.notna())
    trend = daily["uptrend"].map({1.0: "up", 0.0: "down"})
    volw = daily["high_vol"].map({1.0: "volatile", 0.0: "calm"})
    daily["regime"] = (trend + "_" + volw).where(trend.notna() & volw.notna(), "unknown")
    return daily[["index", "ret", "breadth", "volatility", "regime"]]


def attach_regime(features: pd.DataFrame) -> pd.DataFrame:
    reg = market_regimes(features)["regime"]
    out = features.copy()
    out["regime"] = out["trading_date"].map(reg).fillna("unknown")
    return out
