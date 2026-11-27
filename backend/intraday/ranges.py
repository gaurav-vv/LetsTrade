"""Honest range predictions: "80% chance the price stays between A and B" for the next hour and to 15:15.

A gradient-boosted model predicts the SIZE of the coming move (not its direction) from the radar inputs; band
quantiles were fitted on validation months; on the unseen test months the 50/80/90% bands really contained
51/81/91% (to 15:15) and 50/80/90% (1 hour) of outcomes (scripts/server/study_edge.py, data/state/study_edge.json).
Model files: data/state/range_fwd.pkl (to 15:15) and data/state/range_r1h.pkl (next hour).
"""

from __future__ import annotations

import pickle
from pathlib import Path

import numpy as np
import pandas as pd

FILES = {"close": "range_fwd.pkl", "hour": "range_r1h.pkl"}
_cache: dict = {}


def load(state: str | Path = "data/state") -> dict:
    out = {}
    for k, f in FILES.items():
        p = Path(state) / f
        if not p.exists():
            continue
        key = (str(p), p.stat().st_mtime)
        if key not in _cache:
            _cache[key] = pickle.loads(p.read_bytes())  # noqa: S301 - our own file
        out[k] = _cache[key]
    return out


def bands(X: pd.DataFrame, state: str | Path = "data/state") -> list[dict]:
    """One dict per row of X: {"hour"|"close": {"50": [lo, hi], "80": [...], "90": [...], "move": typical Rs move}}."""
    ms = load(state)
    res: list[dict] = [{} for _ in range(len(X))]
    if not ms or X.empty:
        return res
    px = X["close"].to_numpy(float)
    for k, m in ms.items():
        A = X.reindex(columns=m["features"]).replace([np.inf, -np.inf], np.nan).to_numpy(np.float32)
        scale = np.exp(m["model"].predict(A))
        for i in range(len(X)):
            d = {}
            for lvl, b in m["bands"].items():
                lo, hi = px[i] * (1 + b["z_lo"] * scale[i]), px[i] * (1 + b["z_hi"] * scale[i])
                d[lvl.rstrip("%")] = [round(lo, 2), round(hi, 2)]
            if "50" in d:
                d["move"] = round((d["50"][1] - d["50"][0]) / 2, 2)
            res[i][k] = d
    return res
