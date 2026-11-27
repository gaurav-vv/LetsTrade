"""Parser for NSE capital-market bhavcopy files that you download yourself.

Free source: https://www.nseindia.com/all-reports (Capital Market -> daily reports).
This module only PARSES local files; it does not scrape NSE.

Supported formats (auto-detected from headers):
- "full"   : sec_bhavdata_full_DDMMYYYY.csv  (includes delivery quantity)
- "udiff"  : BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv  (format since July 2024)
- "legacy" : cmDDMMMYYYYbhav.csv  (older format)
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from pathlib import Path

import pandas as pd

from backend.data.providers import DataProvider
from backend.data.schema import normalize_bars

EQUITY_SERIES = {"EQ", "BE", "BZ", "SM", "ST"}


def detect_format(columns: Iterable[str]) -> str:
    cols = {c.strip().upper() for c in columns}
    if {"DATE1", "OPEN_PRICE", "CLOSE_PRICE", "TTL_TRD_QNTY"} <= cols:
        return "full"
    if {"TRADDT", "TCKRSYMB", "OPNPRIC", "CLSPRIC"} <= cols:
        return "udiff"
    if {"SYMBOL", "SERIES", "OPEN", "CLOSE", "TOTTRDQTY", "TIMESTAMP"} <= cols:
        return "legacy"
    raise ValueError(f"unrecognized bhavcopy format; columns={sorted(cols)}")


def parse_bhavcopy(df: pd.DataFrame, series: set[str] | None = None) -> pd.DataFrame:
    """Parse one bhavcopy frame into the normalized schema."""
    df = df.rename(columns=lambda c: c.strip())
    upper = {c: c.upper() for c in df.columns}
    df = df.rename(columns=upper)
    fmt = detect_format(df.columns)

    if fmt == "full":
        out = pd.DataFrame(
            {
                "symbol": df["SYMBOL"],
                "series": df["SERIES"],
                "trading_date": pd.to_datetime(df["DATE1"].astype(str).str.strip(), format="%d-%b-%Y"),
                "open": df["OPEN_PRICE"],
                "high": df["HIGH_PRICE"],
                "low": df["LOW_PRICE"],
                "close": df["CLOSE_PRICE"],
                "volume": df["TTL_TRD_QNTY"],
                # DELIV_QTY is '-' for non-delivery series
                "delivery_qty": pd.to_numeric(df["DELIV_QTY"].astype(str).str.strip(), errors="coerce")
                if "DELIV_QTY" in df.columns
                else float("nan"),
            }
        )
    elif fmt == "udiff":
        out = pd.DataFrame(
            {
                "symbol": df["TCKRSYMB"],
                "series": df["SCTYSRS"] if "SCTYSRS" in df.columns else "EQ",
                "isin": df["ISIN"] if "ISIN" in df.columns else "",
                "trading_date": pd.to_datetime(df["TRADDT"].astype(str).str.strip()),
                "open": df["OPNPRIC"],
                "high": df["HGHPRIC"],
                "low": df["LWPRIC"],
                "close": df["CLSPRIC"],
                "volume": df["TTLTRADGVOL"],
            }
        )
    else:  # legacy
        out = pd.DataFrame(
            {
                "symbol": df["SYMBOL"],
                "series": df["SERIES"],
                "isin": df["ISIN"] if "ISIN" in df.columns else "",
                "trading_date": pd.to_datetime(df["TIMESTAMP"].astype(str).str.strip(), format="%d-%b-%Y"),
                "open": df["OPEN"],
                "high": df["HIGH"],
                "low": df["LOW"],
                "close": df["CLOSE"],
                "volume": df["TOTTRDQTY"],
            }
        )

    out["series"] = out["series"].astype(str).str.strip().str.upper()
    prev_col = {"full": "PREV_CLOSE", "udiff": "PRVSCLSGPRIC", "legacy": "PREVCLOSE"}[fmt]
    if prev_col in df.columns:
        out["prev_close"] = pd.to_numeric(df[prev_col].astype(str).str.strip(), errors="coerce").to_numpy()
    if fmt == "full" and "ISIN" not in df.columns:
        out["isin"] = ""
    keep = series if series is not None else EQUITY_SERIES
    out = out[out["series"].isin(keep)]
    return normalize_bars(out, source=f"nse_bhavcopy:{fmt}")


class NSEBhavcopyProvider(DataProvider):
    """Reads every *.csv bhavcopy in a folder."""

    name = "nse_bhavcopy"

    def __init__(self, folder: str | Path, series: set[str] | None = None):
        self.folder = Path(folder)
        self.series = series or {"EQ"}

    def fetch_daily(self, symbols: list[str] | None, start: date | None, end: date | None) -> pd.DataFrame:
        files = sorted(self.folder.glob("*.csv"))
        if not files:
            raise FileNotFoundError(f"no bhavcopy CSV files in {self.folder}")
        frames = [parse_bhavcopy(pd.read_csv(f, skipinitialspace=True), self.series) for f in files]
        bars = pd.concat(frames, ignore_index=True)
        if symbols:
            bars = bars[bars["symbol"].isin([s.upper() for s in symbols])]
        if start:
            bars = bars[bars["trading_date"] >= pd.Timestamp(start)]
        if end:
            bars = bars[bars["trading_date"] <= pd.Timestamp(end)]
        return bars.sort_values(["symbol", "trading_date"]).reset_index(drop=True)
