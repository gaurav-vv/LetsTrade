"""Deterministic synthetic NSE-like daily data for demos and tests.

NOT real market data. Prices follow a seeded random walk with trending and
sideways regimes, so the pipeline has something to trade. Deliberate defects are
injected so validation and execution paths are exercised:

- a 1:5 stock split (face value 10 -> 2) on one symbol: raw prices drop 80%
- a duplicate bar
- a bar with high < low (OHLC violation)
- missing sessions for one symbol
- an upper-circuit-locked day (open = high = low = close, up 5%)
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

SYMBOLS = ["ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT", "GOLF", "HOTEL"]
# A few fixed weekday "holidays" every year (synthetic).
HOLIDAY_MONTH_DAYS = [(1, 26), (3, 8), (8, 15), (10, 2), (11, 12), (12, 25)]


def synthetic_sessions(start: str, end: str) -> pd.DatetimeIndex:
    days = pd.bdate_range(start, end)
    hol = [pd.Timestamp(y, m, d) for y in range(days[0].year, days[-1].year + 1) for m, d in HOLIDAY_MONTH_DAYS]
    return days.difference(pd.DatetimeIndex(hol))


def _regime_drift(n: int, rng: np.random.Generator) -> np.ndarray:
    """Piecewise-constant daily drift: uptrend / sideways / downtrend regimes."""
    drift = np.empty(n)
    i = 0
    while i < n:
        length = int(rng.integers(60, 250))
        drift[i : i + length] = rng.choice([0.0012, 0.0, -0.0009], p=[0.45, 0.35, 0.20])
        i += length
    return drift


def generate(start: str = "2015-01-01", end: str = "2025-12-31", seed: int = 7) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    sessions = synthetic_sessions(start, end)
    n = len(sessions)
    market = rng.normal(0, 0.009, n) + _regime_drift(n, rng)

    rows = []
    for k, sym in enumerate(SYMBOLS):
        beta = 0.7 + 0.1 * k
        idio = rng.normal(0, 0.014, n) + _regime_drift(n, rng) * 0.6
        logret = beta * market + idio
        close = (200 + 150 * k) * np.exp(np.cumsum(logret))
        gap = rng.normal(0, 0.004, n)
        open_ = np.empty(n)
        open_[0] = close[0]
        open_[1:] = close[:-1] * np.exp(gap[1:])
        span = np.abs(rng.normal(0, 0.008, n)) * close
        high = np.maximum(open_, close) + span
        low = np.minimum(open_, close) - span
        volume = np.round(rng.lognormal(np.log(4e5 * (1 + 0.3 * k)), 0.35, n))
        rows.append(
            pd.DataFrame(
                {
                    "symbol": sym,
                    "trading_date": sessions,
                    "open": open_,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                }
            )
        )
    bars = pd.concat(rows, ignore_index=True)

    # Benchmark: market factor index (built before defects, from clean returns).
    bench = pd.DataFrame({"trading_date": sessions, "close": 10_000 * np.exp(np.cumsum(market))})

    # --- Defect 1: split on BRAVO (10 -> 2). Raw prices BEFORE ex-date are 5x the
    # continuous series; volume 1/5.
    ex_date = sessions[n // 2]
    m = (bars["symbol"] == "BRAVO") & (bars["trading_date"] < ex_date)
    bars.loc[m, ["open", "high", "low", "close"]] *= 5.0
    bars.loc[m, "volume"] = np.round(bars.loc[m, "volume"] / 5.0)
    actions = pd.DataFrame(
        [{"symbol": "BRAVO", "ex_date": ex_date.date(), "action": "split", "ratio_from": 10, "ratio_to": 2, "amount": ""}]
    )

    # --- Defect 2: upper-circuit-locked day on CHARLIE.
    c_idx = bars.index[(bars["symbol"] == "CHARLIE")][n // 3]
    prev_close = bars.loc[c_idx - 1, "close"]
    lock = round(prev_close * 1.05, 2)
    bars.loc[c_idx, ["open", "high", "low", "close"]] = lock

    # --- Defect 3: missing sessions on DELTA.
    d_idx = bars.index[(bars["symbol"] == "DELTA")][[400, 401, 402]]
    bars = bars.drop(index=d_idx)

    # --- Defect 4: OHLC violation on ECHO.
    e_idx = bars.index[(bars["symbol"] == "ECHO")][500]
    bars.loc[e_idx, "high"] = bars.loc[e_idx, "low"] * 0.98

    # --- Defect 5: duplicate bar on FOXTROT.
    f_row = bars[bars["symbol"] == "FOXTROT"].iloc[[600]]
    bars = pd.concat([bars, f_row], ignore_index=True)

    for col in ("open", "high", "low", "close"):
        bars[col] = bars[col].round(2)
    bars = bars.sort_values(["symbol", "trading_date"], kind="mergesort").reset_index(drop=True)
    bars["trading_date"] = bars["trading_date"].dt.strftime("%Y-%m-%d")
    bench["trading_date"] = bench["trading_date"].dt.strftime("%Y-%m-%d")
    bench["close"] = bench["close"].round(2)

    holidays = pd.DataFrame(
        {
            "date": [
                pd.Timestamp(y, mo, d).strftime("%Y-%m-%d")
                for y in range(sessions[0].year, sessions[-1].year + 1)
                for mo, d in HOLIDAY_MONTH_DAYS
            ],
            "description": "synthetic holiday",
        }
    )
    return {"prices": bars, "corporate_actions": actions, "benchmark": bench, "holidays": holidays}


def write_sample(folder: str | Path = "data/sample", seed: int = 7) -> dict[str, Path]:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, df in generate(seed=seed).items():
        p = folder / f"{name}.csv"
        df.to_csv(p, index=False)
        paths[name] = p
    return paths
