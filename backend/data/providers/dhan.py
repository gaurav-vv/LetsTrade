"""DhanHQ v2 daily historical-data provider.

Docs: https://dhanhq.co/docs/v2/historical-data/
- POST https://api.dhan.co/v2/charts/historical, header `access-token`.
- Body: securityId, exchangeSegment (NSE_EQ), instrument (EQUITY), fromDate, toDate.
  toDate is NON-inclusive.
- Response: parallel arrays open/high/low/close/volume/timestamp (epoch seconds).

Access: Dhan's Trading APIs are free, but historical data is a Data API, which needs
the Data API subscription (Rs 499 + GST / month at the time of writing). Without it
the API returns an error; use the free NSE bhavcopy files instead.

Symbols are mapped to Dhan security IDs using the public instrument list:
https://images.dhan.co/api-data/api-scrip-master.csv

The access token is read from the DHAN_ACCESS_TOKEN environment variable (.env);
it is never logged or written to run outputs.
"""

from __future__ import annotations

import os
import time
from datetime import date, timedelta
from pathlib import Path

import httpx
import pandas as pd

from backend.core.logging import get_logger
from backend.data.providers import DataProvider
from backend.data.schema import IST, normalize_bars

log = get_logger(__name__)

API_BASE = "https://api.dhan.co/v2"
SCRIP_MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"


class DhanAPIError(RuntimeError):
    pass


def load_security_map(scrip_master: pd.DataFrame, exchange: str = "NSE", series: str = "EQ") -> dict[str, str]:
    """Map trading symbol -> Dhan securityId for cash-equity instruments."""
    df = scrip_master.rename(columns=lambda c: c.strip())
    mask = (
        (df["SEM_EXM_EXCH_ID"].astype(str).str.upper() == exchange)
        & (df["SEM_SEGMENT"].astype(str).str.upper() == "E")
    )
    if "SEM_SERIES" in df.columns and series:
        mask &= df["SEM_SERIES"].astype(str).str.strip().str.upper() == series
    sub = df[mask]
    return dict(
        zip(
            sub["SEM_TRADING_SYMBOL"].astype(str).str.strip().str.upper(),
            sub["SEM_SMST_SECURITY_ID"].astype(str).str.strip(),
        )
    )


def parse_daily_response(payload: dict, symbol: str) -> pd.DataFrame:
    keys = ("open", "high", "low", "close", "volume", "timestamp")
    if not all(k in payload for k in keys):
        raise DhanAPIError(f"unexpected response for {symbol}: keys={sorted(payload)}")
    n = len(payload["timestamp"])
    if any(len(payload[k]) != n for k in keys):
        raise DhanAPIError(f"ragged arrays in response for {symbol}")
    ts = pd.to_datetime(pd.Series(payload["timestamp"], dtype="int64"), unit="s", utc=True)
    df = pd.DataFrame(
        {
            "symbol": symbol,
            # Daily candles are stamped at IST midnight of the session.
            "trading_date": ts.dt.tz_convert(IST).dt.tz_localize(None).dt.normalize(),
            "open": payload["open"],
            "high": payload["high"],
            "low": payload["low"],
            "close": payload["close"],
            "volume": payload["volume"],
        }
    )
    return df


class DhanProvider(DataProvider):
    name = "dhan"

    def __init__(
        self,
        access_token: str | None = None,
        security_map: dict[str, str] | None = None,
        scrip_master_path: str | Path | None = None,
        client: httpx.Client | None = None,
        min_interval_s: float = 0.25,
        chunk_days: int = 365 * 2,
    ):
        self.access_token = access_token or os.environ.get("DHAN_ACCESS_TOKEN", "")
        if not self.access_token:
            raise DhanAPIError("DHAN_ACCESS_TOKEN not set (put it in .env)")
        self._client = client or httpx.Client(base_url=API_BASE, timeout=30.0)
        self._security_map = security_map
        self._scrip_master_path = Path(scrip_master_path) if scrip_master_path else None
        self.min_interval_s = min_interval_s
        self.chunk_days = chunk_days
        self._last_call = 0.0

    # -- instrument mapping -------------------------------------------------
    def security_map(self) -> dict[str, str]:
        if self._security_map is None:
            if self._scrip_master_path and self._scrip_master_path.exists():
                master = pd.read_csv(self._scrip_master_path, low_memory=False)
            else:
                log.info("downloading Dhan scrip master")
                resp = httpx.get(SCRIP_MASTER_URL, timeout=60.0)
                resp.raise_for_status()
                from io import StringIO

                master = pd.read_csv(StringIO(resp.text), low_memory=False)
                if self._scrip_master_path:
                    self._scrip_master_path.parent.mkdir(parents=True, exist_ok=True)
                    master.to_csv(self._scrip_master_path, index=False)
            self._security_map = load_security_map(master)
        return self._security_map

    # -- HTTP ---------------------------------------------------------------
    def _post(self, path: str, body: dict) -> dict:
        wait = self.min_interval_s - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        headers = {"access-token": self.access_token, "Content-Type": "application/json", "Accept": "application/json"}
        for attempt in range(3):
            self._last_call = time.monotonic()
            resp = self._client.post(path, json=body, headers=headers)
            if resp.status_code == 429 or resp.status_code >= 500:
                time.sleep(1.0 * (attempt + 1))
                continue
            if resp.status_code != 200:
                # Never include the token in errors.
                raise DhanAPIError(f"Dhan API {resp.status_code}: {resp.text[:300]}")
            return resp.json()
        raise DhanAPIError(f"Dhan API failed after retries ({resp.status_code})")

    def fetch_symbol(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        sec_id = self.security_map().get(symbol.upper())
        if sec_id is None:
            raise DhanAPIError(f"symbol {symbol} not found in Dhan scrip master (NSE EQ)")
        frames = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, chunk_start + timedelta(days=self.chunk_days - 1))
            body = {
                "securityId": sec_id,
                "exchangeSegment": "NSE_EQ",
                "instrument": "EQUITY",
                "expiryCode": 0,
                "oi": False,
                "fromDate": chunk_start.isoformat(),
                "toDate": (chunk_end + timedelta(days=1)).isoformat(),  # non-inclusive
            }
            payload = self._post("/charts/historical", body)
            frames.append(parse_daily_response(payload, symbol.upper()))
            chunk_start = chunk_end + timedelta(days=1)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def fetch_daily(self, symbols: list[str], start: date, end: date) -> pd.DataFrame:
        frames = []
        for sym in symbols:
            log.info("dhan fetch symbol=%s from=%s to=%s", sym, start, end)
            frames.append(self.fetch_symbol(sym, start, end))
        raw = pd.concat(frames, ignore_index=True)
        raw["security_id"] = raw["symbol"].map(self.security_map())
        bars = normalize_bars(raw, source="dhan:v2")
        return bars.drop_duplicates(["symbol", "trading_date"], keep="last").reset_index(drop=True)
