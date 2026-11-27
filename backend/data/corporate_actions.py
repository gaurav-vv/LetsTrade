"""Corporate-action adjustment (splits and bonus issues).

Input CSV columns: symbol, ex_date, action (split|bonus|dividend), ratio_from, ratio_to,
amount (dividend per share, optional).

- split  "ratio_from -> ratio_to": e.g. face value 10 -> 2 means 1 share becomes 5.
         Prices before ex_date are multiplied by ratio_to / ratio_from (2/10 = 0.2).
- bonus  "ratio_to new for every ratio_from held": e.g. 1:1 bonus -> ratio_from=1, ratio_to=1.
         Prices before ex_date are multiplied by ratio_from / (ratio_from + ratio_to).
- dividend is recorded but NOT price-adjusted in v0.1 (so returns slightly understate
  total return). This is conservative for a long-only strategy and is reported.

Backward adjustment: the most recent prices are unchanged; history is scaled so that
the series is continuous. Raw prices are kept; adjusted values go into adj_* columns.
Volume is scaled inversely so traded value stays comparable.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

ACTIONS = {"split", "bonus", "dividend", "adjust"}


def load_corporate_actions(path: str | Path) -> pd.DataFrame:
    ca = pd.read_csv(path)
    return normalize_corporate_actions(ca)


def normalize_corporate_actions(ca: pd.DataFrame) -> pd.DataFrame:
    required = {"symbol", "ex_date", "action"}
    missing = required - set(ca.columns)
    if missing:
        raise ValueError(f"corporate actions missing columns: {sorted(missing)}")
    out = ca.copy()
    out["symbol"] = out["symbol"].astype("str").str.strip().str.upper()
    out["ex_date"] = pd.to_datetime(out["ex_date"]).dt.normalize()
    out["action"] = out["action"].astype("str").str.strip().str.lower()
    unknown = set(out["action"]) - ACTIONS
    if unknown:
        raise ValueError(f"unknown corporate action types: {sorted(unknown)}")
    for col in ("ratio_from", "ratio_to", "amount"):
        if col not in out.columns:
            out[col] = float("nan")
        out[col] = pd.to_numeric(out[col], errors="coerce")
    return out.sort_values(["symbol", "ex_date"]).reset_index(drop=True)


def price_factor(row: pd.Series) -> float:
    """Multiplier applied to prices strictly before the ex-date."""
    a, b = row["ratio_from"], row["ratio_to"]
    if row["action"] == "split":
        if not (a > 0 and b > 0):
            raise ValueError(f"invalid split ratio for {row['symbol']} {row['ex_date']:%Y-%m-%d}")
        return b / a
    if row["action"] == "bonus":
        if not (a > 0 and b > 0):
            raise ValueError(f"invalid bonus ratio for {row['symbol']} {row['ex_date']:%Y-%m-%d}")
        return a / (a + b)
    if row["action"] == "adjust":
        # Generic factor (e.g. derived from NSE's adjusted previous close): prices before
        # the ex-date are multiplied by ratio_to / ratio_from.
        if not (a > 0 and b > 0):
            raise ValueError(f"invalid adjustment factor for {row['symbol']} {row['ex_date']:%Y-%m-%d}")
        return b / a
    return 1.0


def adjust_for_corporate_actions(bars: pd.DataFrame, actions: pd.DataFrame | None) -> pd.DataFrame:
    """Add adj_open/high/low/close/volume and adj_factor columns."""
    out = bars.copy()
    out["adj_factor"] = 1.0
    if actions is not None and len(actions):
        price_actions = actions[actions["action"].isin(["split", "bonus", "adjust"])]
        for _, row in price_actions.iterrows():
            f = price_factor(row)
            mask = (out["symbol"] == row["symbol"]) & (out["trading_date"] < row["ex_date"])
            out.loc[mask, "adj_factor"] = out.loc[mask, "adj_factor"] * f
    for col in ("open", "high", "low", "close"):
        out[f"adj_{col}"] = out[col] * out["adj_factor"]
    out["adj_volume"] = out["volume"] / out["adj_factor"]
    for col in ("upper_band", "lower_band"):
        if col in out.columns:
            out[f"adj_{col}"] = out[col] * out["adj_factor"]
    return out
