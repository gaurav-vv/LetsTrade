"""Strategy interface.

A strategy turns a feature frame into per-(symbol, trading_date) decisions made AT
THE CLOSE of that date, using only that row and earlier rows. It never sees fills,
prices of later days, or portfolio state; sizing, execution and risk are separate.

Output columns:
- symbol, trading_date
- entry   : bool, open a long position at the next available session open
- exit    : bool, close an existing long at the next available session open
- score   : float, used to rank simultaneous entries (higher first)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import pandas as pd

SIGNAL_COLUMNS = ["symbol", "trading_date", "entry", "exit", "score"]


class Strategy(ABC):
    name: str = "base"

    def __init__(self, **params: Any):
        self.params = {**self.default_params(), **params}
        unknown = set(params) - set(self.default_params())
        if unknown:
            raise ValueError(f"{self.name}: unknown params {sorted(unknown)}")

    @classmethod
    def default_params(cls) -> dict[str, Any]:
        return {}

    @abstractmethod
    def generate(self, features: pd.DataFrame) -> pd.DataFrame:
        """Return a frame with SIGNAL_COLUMNS, one row per input row."""

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "params": self.params}


def finalize_signals(features: pd.DataFrame, entry: pd.Series, exit_: pd.Series, score: pd.Series) -> pd.DataFrame:
    out = features[["symbol", "trading_date"]].copy()
    out["entry"] = entry.fillna(False).astype(bool).to_numpy()
    out["exit"] = exit_.fillna(False).astype(bool).to_numpy()
    out["score"] = score.astype("float64").fillna(0.0).to_numpy()
    return out
