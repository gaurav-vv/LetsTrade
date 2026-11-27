"""Chronological in-sample / out-of-sample / holdout segmentation.

The holdout (after out_of_sample_end) is REMOVED from the data before features or
signals are computed unless explicitly unlocked, so it cannot influence research.
The backtest runs once over the whole allowed period; results are then sliced by
date (equity) and by entry date (trades).
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from backend.core.config import SplitConfig


@dataclass(frozen=True)
class Segment:
    name: str
    start: pd.Timestamp | None
    end: pd.Timestamp | None  # inclusive


def segments(split: SplitConfig) -> list[Segment]:
    is_end = pd.Timestamp(split.in_sample_end)
    oos_end = pd.Timestamp(split.out_of_sample_end)
    segs = [
        Segment("in_sample", None, is_end),
        Segment("out_of_sample", is_end + pd.Timedelta(days=1), oos_end),
    ]
    if split.unlock_holdout:
        segs.append(Segment("holdout", oos_end + pd.Timedelta(days=1), None))
    return segs


def research_cutoff(split: SplitConfig) -> pd.Timestamp | None:
    return None if split.unlock_holdout else pd.Timestamp(split.out_of_sample_end)


def apply_cutoff(bars: pd.DataFrame, split: SplitConfig) -> pd.DataFrame:
    cutoff = research_cutoff(split)
    if cutoff is None:
        return bars
    return bars[bars["trading_date"] <= cutoff].reset_index(drop=True)


def slice_series(s: pd.Series, seg: Segment) -> pd.Series:
    mask = pd.Series(True, index=s.index)
    if seg.start is not None:
        mask &= s.index >= seg.start
    if seg.end is not None:
        mask &= s.index <= seg.end
    return s[mask.to_numpy()]


def slice_trades(trades: pd.DataFrame, seg: Segment) -> pd.DataFrame:
    mask = pd.Series(True, index=trades.index)
    if seg.start is not None:
        mask &= trades["entry_date"] >= seg.start
    if seg.end is not None:
        mask &= trades["entry_date"] <= seg.end
    return trades[mask]


def segment_equity(equity: pd.Series, seg: Segment) -> pd.Series:
    """Equity within the segment, starting from the last value before the segment
    so the first day's return is included."""
    inside = slice_series(equity, seg)
    if seg.start is not None:
        before = equity[equity.index < seg.start]
        if len(before):
            inside = pd.concat([before.iloc[-1:], inside])
    return inside
