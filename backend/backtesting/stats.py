"""Statistics that guard against 'lucky' knowledge.

- date_clustered_tstat: events on the same day are correlated (the whole market moved),
  so we average returns per signal date first, then t-test the daily means.
- benjamini_hochberg: false-discovery-rate control across all entries tested.
- deflated_sharpe: Bailey & Lopez de Prado (2014) - probability the true Sharpe is > 0
  after accounting for the number of trials, skew and kurtosis.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats

EULER_GAMMA = 0.5772156649015329


def date_clustered_tstat(returns: pd.Series, dates: pd.Series) -> dict:
    df = pd.DataFrame({"r": returns.to_numpy(), "d": dates.to_numpy()}).dropna()
    if df.empty:
        return {"n_clusters": 0, "mean": None, "t": None, "p_one_sided": None}
    daily = df.groupby("d")["r"].mean()
    n = len(daily)
    mean = float(daily.mean())
    if n < 3 or daily.std(ddof=1) == 0:
        return {"n_clusters": n, "mean": mean, "t": None, "p_one_sided": None}
    se = daily.std(ddof=1) / math.sqrt(n)
    t = mean / se
    p = float(stats.t.sf(t, df=n - 1))  # H1: mean > 0
    return {"n_clusters": n, "mean": mean, "t": float(t), "p_one_sided": p}


def benjamini_hochberg(pvalues: list[float | None]) -> list[float | None]:
    """Return BH-adjusted q-values (None stays None)."""
    idx = [i for i, p in enumerate(pvalues) if p is not None and not math.isnan(p)]
    m = len(idx)
    q: list[float | None] = [None] * len(pvalues)
    if m == 0:
        return q
    ps = np.array([pvalues[i] for i in idx])
    order = np.argsort(ps)
    ranked = ps[order] * m / (np.arange(m) + 1)
    adj = np.minimum.accumulate(ranked[::-1])[::-1]
    adj = np.clip(adj, 0, 1)
    for k, o in enumerate(order):
        q[idx[o]] = float(adj[k])
    return q


def sharpe_per_trade(returns: pd.Series) -> float | None:
    r = returns.dropna()
    if len(r) < 3 or r.std(ddof=1) == 0:
        return None
    return float(r.mean() / r.std(ddof=1))


def probabilistic_sharpe(sr: float, n: int, skew: float, kurt: float, sr_benchmark: float = 0.0) -> float | None:
    """PSR: P(true SR > sr_benchmark). kurt is NON-excess kurtosis."""
    if n < 3:
        return None
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    if denom <= 0:
        return None
    z = (sr - sr_benchmark) * math.sqrt(n - 1) / math.sqrt(denom)
    return float(stats.norm.cdf(z))


def expected_max_sharpe(trial_sharpes: list[float]) -> float:
    """Expected maximum Sharpe of N independent zero-skill trials with the observed variance."""
    vals = [s for s in trial_sharpes if s is not None and not math.isnan(s)]
    n = len(vals)
    if n < 2:
        return 0.0
    var = float(np.var(vals, ddof=1))
    z1 = stats.norm.ppf(1 - 1 / n)
    z2 = stats.norm.ppf(1 - 1 / (n * math.e))
    return math.sqrt(var) * ((1 - EULER_GAMMA) * z1 + EULER_GAMMA * z2)


def deflated_sharpe(returns: pd.Series, trial_sharpes: list[float]) -> float | None:
    r = returns.dropna()
    sr = sharpe_per_trade(r)
    if sr is None:
        return None
    sr0 = expected_max_sharpe(trial_sharpes)
    return probabilistic_sharpe(sr, len(r), float(stats.skew(r)), float(stats.kurtosis(r, fisher=False)), sr0)


def bootstrap_ci(values: np.ndarray, seed: int = 0, n_boot: int = 2000) -> tuple[float, float] | None:
    if len(values) < 10:
        return None
    rng = np.random.default_rng(seed)
    boots = values[rng.integers(0, len(values), size=(n_boot, len(values)))].mean(axis=1)
    return float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))
