"""Normalized daily-bar schema.

One row per (symbol, trading_date). Prices are in INR, raw (unadjusted) as reported
by the source. Corporate-action adjustment is applied later and stored in separate
`adj_*` columns, never overwriting raw values.

`available_at` is the UTC time at which the bar could actually have been known.
For end-of-day data that is after the close (NSE bhavcopy is typically published
in the evening IST), so a signal from day T can only be acted on at T+1's open.
"""

from __future__ import annotations

import pandas as pd

IST = "Asia/Kolkata"

REQUIRED_COLUMNS = ["symbol", "trading_date", "open", "high", "low", "close", "volume"]

OPTIONAL_COLUMNS = {
    "isin": "str",
    "exchange": "str",
    "series": "str",
    "delivery_qty": "float64",
    "prev_close": "float64",
    "upper_band": "float64",
    "lower_band": "float64",
    "source": "str",
    "available_at": "datetime64[ns, UTC]",
}

PRICE_COLUMNS = ["open", "high", "low", "close"]

# Default publication lag for EOD data: 18:30 IST on the trading date.
DEFAULT_EOD_AVAILABLE_TIME = pd.Timedelta(hours=18, minutes=30)
# NSE cash market opens 09:15 IST.
MARKET_OPEN_TIME = pd.Timedelta(hours=9, minutes=15)


class SchemaError(ValueError):
    pass


def ist_time_on(trading_date: pd.Series | pd.Timestamp, offset: pd.Timedelta):
    """Return the UTC timestamp for `offset` after IST midnight of `trading_date`."""
    if isinstance(trading_date, pd.Series):
        return (trading_date + offset).dt.tz_localize(IST).dt.tz_convert("UTC")
    return (pd.Timestamp(trading_date) + offset).tz_localize(IST).tz_convert("UTC")


def normalize_bars(df: pd.DataFrame, source: str | None = None) -> pd.DataFrame:
    """Coerce a frame into the normalized schema. Does not drop invalid rows (see validation)."""
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise SchemaError(f"missing required columns: {missing}")

    out = df.copy()
    out["symbol"] = out["symbol"].astype("str").str.strip().str.upper()
    out["trading_date"] = pd.to_datetime(out["trading_date"]).dt.tz_localize(None).dt.normalize()
    for col in PRICE_COLUMNS:
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")
    out["volume"] = pd.to_numeric(out["volume"], errors="coerce").astype("float64")

    for col, dtype in OPTIONAL_COLUMNS.items():
        if col == "available_at":
            continue
        if col in out.columns:
            if dtype == "float64":
                out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")
            else:
                out[col] = out[col].astype("str").str.strip()

    if source is not None:
        out["source"] = source
    elif "source" not in out.columns:
        out["source"] = "unknown"

    if "exchange" not in out.columns:
        out["exchange"] = "NSE"

    if "available_at" in out.columns:
        out["available_at"] = pd.to_datetime(out["available_at"], utc=True)
    else:
        out["available_at"] = ist_time_on(out["trading_date"], DEFAULT_EOD_AVAILABLE_TIME)

    out = out.sort_values(["symbol", "trading_date"], kind="mergesort").reset_index(drop=True)
    return out
