"""Candlestick and range patterns as boolean features (1.0 / 0.0).

Definitions follow common textbook descriptions (e.g. Nison, "Japanese Candlestick
Charting Techniques"). Each one is a precise, testable reading of a vague idea; other
definitions exist, and the Knowledge Library records which one was tested.
All use only the current and previous bars.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def candle_patterns(o: pd.Series, h: pd.Series, l: pd.Series, c: pd.Series) -> pd.DataFrame:
    body = (c - o).abs()
    rng = (h - l).replace(0, np.nan)
    upper_wick = h - np.maximum(o, c)
    lower_wick = np.minimum(o, c) - l
    po, pc = o.shift(1), c.shift(1)

    bullish_engulfing = (pc < po) & (c > o) & (o <= pc) & (c >= po) & (body > (po - pc).abs())
    bearish_engulfing = (pc > po) & (c < o) & (o >= pc) & (c <= po) & (body > (po - pc).abs())
    hammer = (lower_wick >= 2 * body) & (upper_wick <= 0.3 * body.clip(lower=1e-12) + 0.1 * rng) & (body > 0)
    doji = body <= 0.1 * rng
    inside_bar = (h < h.shift(1)) & (l > l.shift(1))

    ranges = h - l
    nr7 = ranges <= ranges.rolling(7, min_periods=7).min()

    out = pd.DataFrame(
        {
            "bullish_engulfing": bullish_engulfing,
            "bearish_engulfing": bearish_engulfing,
            "hammer": hammer,
            "doji": doji,
            "inside_bar": inside_bar,
            "nr7": nr7,
        }
    )
    return out.fillna(False).astype("float64")
