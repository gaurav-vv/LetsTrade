from __future__ import annotations

import numpy as np
import pandas as pd


def simple_returns(close: pd.Series) -> pd.Series:
    return close / close.shift(1) - 1.0


def log_returns(close: pd.Series) -> pd.Series:
    return np.log(close / close.shift(1))
