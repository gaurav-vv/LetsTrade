"""Fill model for daily bars.

- Orders decided at the close of day t execute at the OPEN of the first session whose
  open time (09:15 IST) is at/after the signal bar's `available_at`.
- Slippage is applied against the trader (buy higher, sell lower).
- Circuit locks: a stock locked at its upper band cannot be bought; one locked at its
  lower band cannot be sold (the sell is retried next session).
- Stop-loss: if the day's low touches the stop, exit at the stop, or at the open if
  the stock gapped below it.
"""

from __future__ import annotations

import math

import pandas as pd

_EPS = 1e-9


def buy_price(open_: float, slippage_bps: float) -> float:
    return open_ * (1.0 + slippage_bps / 10_000.0)


def sell_price(open_: float, slippage_bps: float) -> float:
    return open_ * (1.0 - slippage_bps / 10_000.0)


def _band(bar: pd.Series, name: str) -> float:
    v = bar.get(name, float("nan"))
    return float(v) if v is not None and not pd.isna(v) else float("nan")


def is_upper_circuit_locked(bar: pd.Series, prev_close: float | None, prefix: str = "adj_") -> bool:
    """Whole session traded at a single price at the upper band (no sellers)."""
    h, low, c = bar[f"{prefix}high"], bar[f"{prefix}low"], bar[f"{prefix}close"]
    if abs(h - low) > _EPS * max(1.0, h):
        return False
    band = _band(bar, f"{prefix}upper_band")
    if not math.isnan(band):
        return c >= band * (1 - 1e-6)
    return prev_close is not None and c > prev_close


def is_lower_circuit_locked(bar: pd.Series, prev_close: float | None, prefix: str = "adj_") -> bool:
    h, low, c = bar[f"{prefix}high"], bar[f"{prefix}low"], bar[f"{prefix}close"]
    if abs(h - low) > _EPS * max(1.0, h):
        return False
    band = _band(bar, f"{prefix}lower_band")
    if not math.isnan(band):
        return c <= band * (1 + 1e-6)
    return prev_close is not None and c < prev_close


def stop_fill(open_: float, low: float, stop: float, slippage_bps: float) -> float | None:
    """Return the stop exit price if triggered on this bar, else None."""
    if low > stop:
        return None
    base = min(open_, stop)
    return sell_price(base, slippage_bps)
