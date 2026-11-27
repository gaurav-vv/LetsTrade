"""Technical indicators with standard definitions.

- EMA: alpha = 2 / (n + 1), seeded with the first value, NaN until n bars exist
  (warm-up), so early values are not trusted.
- RSI / ATR: Wilder's smoothing (alpha = 1 / n), seeded with the simple mean of the
  first n values, matching the original definition used by most charting platforms.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(x: pd.Series, n: int) -> pd.Series:
    return x.rolling(n, min_periods=n).mean()


def ema(x: pd.Series, n: int) -> pd.Series:
    out = x.ewm(span=n, adjust=False, min_periods=n).mean()
    return out


def _wilder(x: pd.Series, n: int) -> pd.Series:
    """Wilder smoothing seeded with the SMA of the first n valid values."""
    values = x.to_numpy(dtype="float64")
    out = np.full(len(values), np.nan)
    valid = np.flatnonzero(~np.isnan(values))
    if len(valid) < n:
        return pd.Series(out, index=x.index)
    first = valid[0]
    # Require the first n values after `first` to be contiguous and non-NaN.
    seed_end = first + n
    if np.isnan(values[first:seed_end]).any():
        return pd.Series(out, index=x.index)
    out[seed_end - 1] = values[first:seed_end].mean()
    for i in range(seed_end, len(values)):
        v = values[i]
        prev = out[i - 1]
        out[i] = prev if np.isnan(v) else prev + (v - prev) / n
    return pd.Series(out, index=x.index)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = _wilder(gain, n)
    avg_loss = _wilder(loss, n)
    rs = avg_gain / avg_loss
    out = 100.0 - 100.0 / (1.0 + rs)
    # No losses in window -> RSI 100; no movement at all -> 50.
    out = out.where(avg_loss != 0, 100.0)
    out = out.where(~((avg_gain == 0) & (avg_loss == 0)), 50.0)
    return out.where(avg_gain.notna())


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    tr.iloc[0] = high.iloc[0] - low.iloc[0] if len(tr) else np.nan
    return tr


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    return _wilder(true_range(high, low, close), n)


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "macd_signal": sig, "macd_hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    width = (upper - lower) / mid
    pct_b = (close - lower) / (upper - lower)
    return pd.DataFrame({"bb_mid": mid, "bb_upper": upper, "bb_lower": lower, "bb_width": width, "bb_pctb": pct_b})


def stochastic(high: pd.Series, low: pd.Series, close: pd.Series, k: int = 14, d: int = 3) -> pd.DataFrame:
    hh = high.rolling(k, min_periods=k).max()
    ll = low.rolling(k, min_periods=k).min()
    rng = (hh - ll).replace(0, np.nan)
    pct_k = 100 * (close - ll) / rng
    return pd.DataFrame({"stoch_k": pct_k, "stoch_d": pct_k.rolling(d, min_periods=d).mean()})


def adx(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.DataFrame:
    """Wilder's ADX with +DI / -DI."""
    up = high.diff()
    down = -low.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=high.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=high.index)
    plus_dm.iloc[0] = np.nan
    minus_dm.iloc[0] = np.nan
    tr = true_range(high, low, close)
    tr.iloc[0] = np.nan
    atr_n = _wilder(tr, n)
    plus_di = 100 * _wilder(plus_dm, n) / atr_n
    minus_di = 100 * _wilder(minus_dm, n) / atr_n
    denom = (plus_di + minus_di).replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / denom
    return pd.DataFrame({"adx": _wilder(dx, n), "plus_di": plus_di, "minus_di": minus_di})


def donchian(high: pd.Series, low: pd.Series, n: int = 20) -> pd.DataFrame:
    """Channel of the PREVIOUS n bars (today excluded), so 'close > donchian_high' is a breakout."""
    return pd.DataFrame(
        {
            f"donchian_high_{n}": high.shift(1).rolling(n, min_periods=n).max(),
            f"donchian_low_{n}": low.shift(1).rolling(n, min_periods=n).min(),
        }
    )


def roc(close: pd.Series, n: int) -> pd.Series:
    return close / close.shift(n) - 1.0


def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    direction = np.sign(close.diff()).fillna(0.0)
    return (direction * volume).cumsum()
