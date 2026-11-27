"""Baseline hypothesis (declared before testing, not tuned on the holdout):

Entry (at close of day t, executed at t+1 open):
    EMA(fast) crosses above EMA(slow)     -- fresh trend
    AND close > EMA(trend)                -- long-term uptrend filter
    AND 20-day return > min_momentum      -- momentum filter
Exit:
    EMA(fast) crosses back below EMA(slow), or the engine's ATR stop / max-hold.

This is a pipeline test, not a claim of profitability.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from backend.strategies.base import Strategy, finalize_signals


class EmaTrendStrategy(Strategy):
    name = "ema_trend"

    @classmethod
    def default_params(cls) -> dict[str, Any]:
        return {"fast": 20, "slow": 50, "trend": 200, "min_momentum": 0.0, "price_col": "adj_close"}

    def generate(self, features: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        f, s, t = f"ema_{p['fast']}", f"ema_{p['slow']}", f"ema_{p['trend']}"
        for col in (f, s, t, "ret_20d", p["price_col"]):
            if col not in features.columns:
                raise KeyError(f"ema_trend needs feature column '{col}'")
        df = features.sort_values(["symbol", "trading_date"])
        above = df[f] > df[s]
        prev_above = above.groupby(df["symbol"]).shift(1)
        valid = df[[f, s, t, "ret_20d"]].notna().all(axis=1)
        prev_valid = valid.groupby(df["symbol"]).shift(1).fillna(False).astype(bool)

        cross_up = above & (prev_above == False) & prev_valid  # noqa: E712
        cross_down = ~above & (prev_above == True) & prev_valid  # noqa: E712
        entry = valid & cross_up & (df[p["price_col"]] > df[t]) & (df["ret_20d"] > p["min_momentum"])
        out = finalize_signals(df, entry, cross_down & valid, df["ret_20d"])
        return out.loc[df.index].sort_values(["symbol", "trading_date"]).reset_index(drop=True)
