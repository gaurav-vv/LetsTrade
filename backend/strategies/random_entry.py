"""Random-entry baseline: enters with fixed probability per symbol-day (seeded).

Run with the same sizing, stops, costs and max-hold as the real strategy. If the
real strategy can't beat most random runs, its "edge" is indistinguishable from luck.
Requires a warm-up so it trades over the same period as indicator-based strategies.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from backend.strategies.base import Strategy, finalize_signals


class RandomEntryStrategy(Strategy):
    name = "random_entry"

    @classmethod
    def default_params(cls) -> dict[str, Any]:
        return {"entry_prob": 0.02, "seed": 0, "warmup_col": "ema_200"}

    def generate(self, features: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        df = features.sort_values(["symbol", "trading_date"]).reset_index(drop=True)
        rng = np.random.default_rng(p["seed"])
        draws = pd.Series(rng.random(len(df)), index=df.index)
        ready = df[p["warmup_col"]].notna() if p["warmup_col"] in df.columns else pd.Series(True, index=df.index)
        entry = (draws < p["entry_prob"]) & ready
        score = pd.Series(rng.random(len(df)), index=df.index)
        return finalize_signals(df, entry, pd.Series(False, index=df.index), score)
