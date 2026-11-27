"""Feature calculations.

All features at row t use only data up to and including bar t (causal). Because a
daily bar is only known after the close, the backtester acts on them at t+1's open.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from backend.features.patterns import candle_patterns
from backend.features.returns import log_returns, simple_returns
from backend.features.technical import adx, atr, bollinger, donchian, ema, macd, obv, roc, rsi, sma, stochastic
from backend.features.volume import avg_turnover, volume_ratio


def _symbol_features(g: pd.DataFrame, p: str) -> pd.DataFrame:
    o, h, l, c, v = (g[f"{p}{x}"] for x in ("open", "high", "low", "close", "volume"))
    f: dict[str, pd.Series] = {}
    f["ret_1d"] = simple_returns(c)
    f["logret_1d"] = log_returns(c)
    for n in (5, 20, 60, 120, 250):
        f[f"ret_{n}d"] = roc(c, n)
    for n in (10, 20, 50, 100, 200):
        f[f"ema_{n}"] = ema(c, n)
    for n in (20, 50, 200):
        f[f"sma_{n}"] = sma(c, n)
    f["rsi_14"] = rsi(c, 14)
    f["rsi_2"] = rsi(c, 2)
    f["atr_14"] = atr(h, l, c, 14)
    f["atr_pct"] = f["atr_14"] / c
    f["vol_ratio_20"] = volume_ratio(v, 20)
    # Turnover uses RAW prices x RAW volume (actual rupees traded).
    f["avg_turnover_20"] = avg_turnover(g["close"], g["volume"], 20)
    f["volatility_20"] = f["logret_1d"].rolling(20, min_periods=20).std() * np.sqrt(252)

    out = pd.DataFrame(f, index=g.index)
    extra = [
        macd(c),
        bollinger(c),
        stochastic(h, l, c),
        adx(h, l, c),
        donchian(h, l, 20),
        donchian(h, l, 55),
        candle_patterns(o, h, l, c),
    ]
    out = pd.concat([out, *extra], axis=1)
    out["obv"] = obv(c, v)
    out["obv_slope_20"] = out["obv"] - out["obv"].shift(20)

    out["high_252"] = h.rolling(252, min_periods=252).max()
    out["low_252"] = l.rolling(252, min_periods=252).min()
    out["dist_52w_high"] = c / out["high_252"] - 1.0
    out["bb_width_min_120"] = out["bb_width"].rolling(120, min_periods=120).min()
    out["gap_pct"] = o / c.shift(1) - 1.0
    out["higher_high_low"] = ((h > h.shift(1)) & (l > l.shift(1))).astype("float64")

    if "delivery_qty" in g.columns:
        dq = g["delivery_qty"].astype("float64")
        out["delivery_pct"] = dq / g["volume"].replace(0, np.nan)
        out["delivery_pct_avg_20"] = out["delivery_pct"].shift(1).rolling(20, min_periods=10).mean()
    else:
        out["delivery_pct"] = np.nan
        out["delivery_pct_avg_20"] = np.nan

    d = g["trading_date"]
    out["day_of_week"] = d.dt.day_of_week.astype("float64")  # 0=Mon
    out["month"] = d.dt.month.astype("float64")
    nxt = d.shift(-1)  # the calendar is known in advance, so this is not look-ahead
    out["is_month_end"] = (nxt.dt.month != d.dt.month).astype("float64").where(nxt.notna(), np.nan)
    return out


def add_market_features(df: pd.DataFrame) -> pd.DataFrame:
    """Cross-sectional breadth and market-regime features (same value for all symbols on a date)."""
    per_day = df.groupby("trading_date").agg(
        breadth_above_200=("_above_200", "mean"),
        market_ret_1d=("ret_1d", "mean"),
    )
    per_day["market_index"] = (1 + per_day["market_ret_1d"].fillna(0)).cumprod()
    per_day["market_ema_200"] = per_day["market_index"].ewm(span=200, adjust=False, min_periods=200).mean()
    per_day["market_uptrend"] = (per_day["market_index"] > per_day["market_ema_200"]).astype("float64").where(
        per_day["market_ema_200"].notna()
    )
    per_day["market_ret_60d"] = per_day["market_index"].pct_change(60)
    merged = df.merge(per_day.drop(columns=["market_index", "market_ema_200"]), left_on="trading_date",
                      right_index=True, how="left")
    merged["rel_strength_60"] = merged["ret_60d"] - merged["market_ret_60d"]
    return merged.drop(columns=["_above_200"])


def add_features(bars: pd.DataFrame, price_prefix: str = "adj_") -> pd.DataFrame:
    """Add the standard feature set per symbol plus market-wide features. Expects adjusted columns."""
    out = bars.sort_values(["symbol", "trading_date"]).reset_index(drop=True)
    if out.empty:
        return out
    parts = [_symbol_features(g, price_prefix) for _, g in out.groupby("symbol", sort=True)]
    feats = pd.concat(parts).loc[out.index]
    out = pd.concat([out, feats], axis=1)
    out["_above_200"] = (out[f"{price_prefix}close"] > out["sma_200"]).astype("float64").where(out["sma_200"].notna())
    out = add_market_features(out)
    return out.sort_values(["symbol", "trading_date"]).reset_index(drop=True)


__all__ = [
    "add_features",
    "adx",
    "atr",
    "avg_turnover",
    "bollinger",
    "candle_patterns",
    "donchian",
    "ema",
    "log_returns",
    "macd",
    "obv",
    "roc",
    "rsi",
    "simple_returns",
    "sma",
    "stochastic",
    "volume_ratio",
]
