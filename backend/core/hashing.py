"""Deterministic hashing for configs, data and results (reproducibility checks)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pandas as pd


def hash_obj(obj: Any) -> str:
    """SHA-256 of a JSON-serializable object with sorted keys."""
    payload = json.dumps(obj, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def hash_frame(df: pd.DataFrame) -> str:
    """SHA-256 of a DataFrame's content (values, column names and order)."""
    h = hashlib.sha256()
    h.update(",".join(map(str, df.columns)).encode("utf-8"))
    if len(df):
        row_hashes = pd.util.hash_pandas_object(df.reset_index(drop=True), index=False)
        h.update(row_hashes.to_numpy().tobytes())
    return h.hexdigest()
