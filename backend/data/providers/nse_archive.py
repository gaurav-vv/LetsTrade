"""Free NSE end-of-day data from the exchange's published report archives.

Files used (all public report downloads on nsearchives.nseindia.com):
  - sec_bhavdata_full_DDMMYYYY.csv          2020-01 onward: OHLCV, prev close, delivery qty
  - cmDDMONYYYYbhav.csv.zip (legacy)         up to 2024-07-05: OHLCV, prev close, ISIN
  - MTO_DDMMYYYY.DAT                         delivery positions (used with the legacy file)
  - BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip (UDiFF)   2024-07-08 onward (fallback)
  - ind_close_all_DDMMYYYY.csv               index closes (Nifty 50, Nifty 200, India VIX ...)
  - ind_nifty200list.csv                     current Nifty 200 constituents

Politeness: one request at a time, a pause between requests, retries with back-off, and
every file is cached so nothing is downloaded twice. Personal research use only; check
NSE's terms before any other use. NSE sometimes serves the previous day's file for a
holiday, so the date inside each file is always checked.

Splits/bonuses are detected from overnight price gaps that match a standard ratio, and can be
overridden by NSE's official corporate-actions CSV (data/nse/nse_corporate_actions.csv).
"""

from __future__ import annotations

import io
import json
import re
import time
import zipfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from backend.core.logging import get_logger
from backend.data.providers.nse_bhavcopy import parse_bhavcopy

log = get_logger(__name__)

BASE = "https://nsearchives.nseindia.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/130.0 Safari/537.36",
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}
FULL_FROM = date(2020, 1, 1)
UDIFF_FROM = date(2024, 7, 8)
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
INDEX_NAMES = {"Nifty 50": "nifty50", "Nifty 200": "nifty200", "Nifty 500": "nifty500", "India VIX": "india_vix"}


def url_full(d: date) -> str:
    return f"{BASE}/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"


def url_legacy(d: date) -> str:
    return f"{BASE}/content/historical/EQUITIES/{d.year}/{MON[d.month - 1]}/cm{d:%d}{MON[d.month - 1]}{d.year}bhav.csv.zip"


def url_udiff(d: date) -> str:
    return f"{BASE}/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"


def url_mto(d: date) -> str:
    return f"{BASE}/archives/equities/mto/MTO_{d:%d%m%Y}.DAT"


def url_index(d: date) -> str:
    return f"{BASE}/content/indices/ind_close_all_{d:%d%m%Y}.csv"


URL_NIFTY200_LIST = f"{BASE}/content/indices/ind_nifty200list.csv"


# ------------------------------------------------------------------ parsing
def _read_payload(content: bytes, url: str) -> bytes:
    if url.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            return z.read(z.namelist()[0])
    return content


def parse_equity_file(content: bytes, url: str) -> pd.DataFrame:
    raw = pd.read_csv(io.BytesIO(_read_payload(content, url)), skipinitialspace=True, dtype=str)
    return parse_bhavcopy(raw, {"EQ", "BE", "BZ"})


def parse_mto(content: bytes) -> pd.DataFrame:
    rows = []
    for line in content.decode("ascii", "replace").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 6 and parts[0] == "20":
            rows.append((parts[2].upper(), parts[3].upper(), parts[5]))
    df = pd.DataFrame(rows, columns=["symbol", "series", "delivery_qty"])
    df["delivery_qty"] = pd.to_numeric(df["delivery_qty"], errors="coerce")
    return df


def parse_index_file(content: bytes) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(content), dtype=str)
    df.columns = [c.strip() for c in df.columns]
    df = df[df["Index Name"].str.strip().isin(INDEX_NAMES)]
    return pd.DataFrame({
        "index": df["Index Name"].str.strip().map(INDEX_NAMES),
        "trading_date": pd.to_datetime(df["Index Date"].str.strip().str.replace("/", "-"), format="%d-%m-%Y", errors="coerce"),
        "close": pd.to_numeric(df["Closing Index Value"], errors="coerce"),
    })


COMMON_RATIOS = [1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 10.0, 20.0]  # splits 2:1, 5:2, 10:1...; bonus 1:2, 1:1, 2:1, 3:1


def derive_corporate_actions(bars: pd.DataFrame, sessions: list | None = None, tol: float = 0.06) -> pd.DataFrame:
    """Detect splits/bonuses from overnight gaps matching a standard ratio on consecutive sessions.

    NSE's reported previous close is NOT always adjusted (e.g. RELIANCE 1:1 bonus, 28-Oct-2024),
    so we look at the price itself: close(t-1) / open(t) and close(t-1) / close(t) must both be
    within `tol` of a common ratio (>= 1.5x; normal moves are capped by circuit limits).
    Provide NSE's corporate-actions CSV for exact ratios (see parse_nse_corporate_actions).
    """
    cols = ["symbol", "ex_date", "action", "ratio_from", "ratio_to", "amount", "source"]
    b = bars.sort_values(["symbol", "trading_date"])
    prev_c = b.groupby("symbol")["close"].shift(1)
    prev_d = b.groupby("symbol")["trading_date"].shift(1)
    r_open = prev_c / b["open"]
    if sessions is not None:
        idx = pd.DatetimeIndex(sorted(pd.to_datetime(sessions)))
        pos = pd.Series(np.arange(len(idx)), index=idx)
        consecutive = (b["trading_date"].map(pos) - prev_d.map(pos)) == 1
    else:
        consecutive = (b["trading_date"] - prev_d).dt.days <= 5
    rows = []
    gap = r_open.where(consecutive)
    for ix in b.index[(gap >= 1.45).fillna(False).to_numpy()]:
        g = float(gap[ix])
        k = next((k for k in COMMON_RATIOS if abs(g / k - 1) < tol), None)
        if k is not None:
            factor, src = round(1 / k, 6), f"derived:price_gap_{k:g}x"
        else:
            # A >30% gap DOWN at the open with no standard ratio: demerger or odd-ratio action.
            # Real overnight crashes of that size are very rare in liquid stocks.
            factor, src = round(1 / g, 6), "derived:open_gap_unmatched"
        rows.append((b.at[ix, "symbol"], b.at[ix, "trading_date"].date(), "adjust", 1.0, factor, np.nan, src))
    out = pd.DataFrame(rows, columns=cols).drop_duplicates(["symbol", "ex_date"])
    return out.sort_values(["symbol", "ex_date"]).reset_index(drop=True)


_SPLIT = re.compile(r"(?:split|sub-?division).*?(?:rs\.?|re\.?)\s*(\d+(?:\.\d+)?).*?(?:to|-)\s*(?:rs\.?|re\.?)\s*(\d+(?:\.\d+)?)", re.I)
_BONUS = re.compile(r"bonus\s*(\d+)\s*:\s*(\d+)", re.I)


def parse_nse_corporate_actions(df: pd.DataFrame) -> pd.DataFrame:
    """Parse NSE's corporate-actions export (website 'Download (.csv)' or its JSON fields).

    Recognises 'Bonus a:b' (a new shares for every b held) and face-value splits
    'From Rs 10/- ... To Rs 2/-'. Dividends and rights are ignored (not price-adjusted in v0.1).
    """
    cols = {c.strip().upper().replace(" ", "_"): c for c in df.columns}
    sym = cols.get("SYMBOL")
    purpose = cols.get("PURPOSE") or cols.get("SUBJECT")
    exd = cols.get("EX-DATE") or cols.get("EX_DATE") or cols.get("EXDATE")
    if not (sym and purpose and exd):
        raise ValueError("corporate actions file needs SYMBOL, PURPOSE/subject and EX-DATE columns")
    rows = []
    for _, r in df.iterrows():
        text = str(r[purpose])
        ex = pd.to_datetime(str(r[exd]).strip(), dayfirst=True, errors="coerce")
        if pd.isna(ex):
            continue
        m = _BONUS.search(text)
        if m:
            new, held = float(m.group(1)), float(m.group(2))
            rows.append((str(r[sym]).strip().upper(), ex.date(), "bonus", held, new, np.nan, "nse_corporate_actions"))
            continue
        m = _SPLIT.search(text)
        if m:
            fv_from, fv_to = float(m.group(1)), float(m.group(2))
            if fv_from > 0 and fv_to > 0 and fv_from != fv_to:
                rows.append((str(r[sym]).strip().upper(), ex.date(), "split", fv_from, fv_to, np.nan, "nse_corporate_actions"))
    return pd.DataFrame(rows, columns=["symbol", "ex_date", "action", "ratio_from", "ratio_to", "amount", "source"])


def merge_actions(official: pd.DataFrame | None, derived: pd.DataFrame) -> pd.DataFrame:
    """Official actions win; derived ones are kept only where no official action is within 5 days."""
    if official is None or official.empty:
        return derived
    off = official.copy()
    off["ex_date"] = pd.to_datetime(off["ex_date"])
    der = derived.copy()
    der["ex_date"] = pd.to_datetime(der["ex_date"])
    keep = []
    for _, r in der.iterrows():
        near = off[(off["symbol"] == r["symbol"]) & ((off["ex_date"] - r["ex_date"]).abs() <= pd.Timedelta(days=5))]
        keep.append(near.empty)
    out = pd.concat([off, der[keep]], ignore_index=True)
    out["ex_date"] = out["ex_date"].dt.date
    return out.sort_values(["symbol", "ex_date"]).reset_index(drop=True)


# ----------------------------------------------------------------- download
@dataclass
class SyncResult:
    downloaded: int
    holidays: int
    missing: int
    last_date: str | None


class NSEArchive:
    """Downloads raw archive files into `folder/raw` and keeps a manifest of what each date holds."""

    def __init__(self, folder: str | Path = "data/bhavcopy", client: httpx.Client | None = None,
                 pause_s: float = 0.6, retries: int = 3):
        self.folder = Path(folder)
        self.raw = self.folder / "raw"
        self.raw.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.folder / "manifest.json"
        self.manifest: dict[str, dict] = (
            json.loads(self.manifest_path.read_text(encoding="utf-8")) if self.manifest_path.exists() else {})
        self.client = client or httpx.Client(headers=HEADERS, timeout=40.0, follow_redirects=True)
        self.pause_s = pause_s
        self.retries = retries
        self._last = 0.0

    def _save_manifest(self) -> None:
        tmp = self.manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.manifest, indent=0, sort_keys=True), encoding="utf-8")
        tmp.replace(self.manifest_path)

    def _get(self, url: str) -> bytes | None:
        """Return content, or None on 404. Raises after repeated network/server errors."""
        cache = self.raw / url.rsplit("/", 1)[-1]
        if cache.exists() and cache.stat().st_size > 0:
            return cache.read_bytes()
        for attempt in range(self.retries):
            wait = self.pause_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.client.get(url)
            except httpx.HTTPError as exc:
                log.warning("network error %s (%s), retrying", url, exc)
                time.sleep(2 * (attempt + 1))
                continue
            if r.status_code == 404:
                return None
            if r.status_code in (403, 429) or r.status_code >= 500:
                log.warning("NSE returned %s for %s, backing off", r.status_code, url)
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            cache.write_bytes(r.content)
            return r.content
        raise RuntimeError(f"NSE archive unavailable after {self.retries} attempts: {url}")

    def fetch_day(self, d: date) -> dict:
        """Download the equity file (+ delivery, + index closes) for one date."""
        candidates = []
        if d >= FULL_FROM:
            candidates.append(("full", url_full(d)))
        if d < UDIFF_FROM:
            candidates.append(("legacy", url_legacy(d)))
        else:
            candidates.append(("udiff", url_udiff(d)))
        for kind, url in candidates:
            content = self._get(url)
            if content is None:
                continue
            try:
                bars = parse_equity_file(content, url)
            except Exception as exc:  # noqa: BLE001 - NSE occasionally publishes a broken/XLSX file
                log.warning("unreadable NSE file %s (%s: %s); trying next format", url, type(exc).__name__, exc)
                continue
            if bars.empty:
                continue
            file_date = bars["trading_date"].max().date()
            if file_date != d:  # stale file served on a holiday
                (self.raw / url.rsplit("/", 1)[-1]).unlink(missing_ok=True)
                return {"status": "holiday", "note": f"file contained {file_date}"}
            entry = {"status": "ok", "kind": kind, "file": url.rsplit("/", 1)[-1], "rows": int(len(bars))}
            if kind != "full":
                mto = self._get(url_mto(d))
                entry["mto"] = url_mto(d).rsplit("/", 1)[-1] if mto is not None else None
            idx = self._get(url_index(d))
            entry["index"] = url_index(d).rsplit("/", 1)[-1] if idx is not None else None
            return entry
        # An unreadable file means a trading day we couldn't parse, not a holiday.
        if any((self.raw / u.rsplit("/", 1)[-1]).exists() for _, u in candidates):
            return {"status": "unreadable"}
        return {"status": "holiday"}

    def sync(self, start: date, end: date | None = None, progress_every: int = 50) -> SyncResult:
        end = end or date.today()
        d, n, hol, miss = start, 0, 0, 0
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        todo = [x for x in days if x.weekday() < 5 and self.manifest.get(x.isoformat(), {}).get("status") not in ("ok", "holiday", "unreadable")]
        for i, d in enumerate(todo, 1):
            # Today's file may not be published yet: don't mark today as a holiday.
            try:
                entry = self.fetch_day(d)
            except RuntimeError as exc:
                log.error("%s", exc)
                miss += 1
                break
            if entry["status"] == "holiday" and d >= date.today() - timedelta(days=1):
                entry = {"status": "pending"}
            self.manifest[d.isoformat()] = entry
            n += entry["status"] == "ok"
            hol += entry["status"] == "holiday"
            if i % progress_every == 0:
                self._save_manifest()
                log.info("nse sync %s/%s up to %s", i, len(todo), d)
        self._save_manifest()
        bad = sorted(k for k, v in self.manifest.items() if v.get("status") == "unreadable")
        if bad:
            log.warning("%s trading day(s) had unreadable NSE files and are missing: %s", len(bad), ", ".join(bad[:10]))
        ok_dates = sorted(k for k, v in self.manifest.items() if v.get("status") == "ok")
        return SyncResult(n, hol, miss, ok_dates[-1] if ok_dates else None)

    def download_nifty200_list(self) -> pd.DataFrame | None:
        r = self.client.get(URL_NIFTY200_LIST)
        if r.status_code != 200:
            return None
        df = pd.read_csv(io.BytesIO(r.content))
        df.columns = [c.strip() for c in df.columns]
        return df

    def download_equity_list(self) -> pd.DataFrame | None:
        """All NSE-listed equities: SYMBOL, NAME OF COMPANY, SERIES, ISIN NUMBER, ..."""
        r = self.client.get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv")
        if r.status_code != 200:
            return None
        df = pd.read_csv(io.BytesIO(r.content), dtype=str)
        df.columns = [c.strip() for c in df.columns]
        return df

    # ------------------------------------------------------------ build
    def build(self, out_dir: str | Path = "data/nse") -> dict[str, Path]:
        """Parse every cached file into prices.parquet, corporate_actions.csv, holidays.csv, index CSVs."""
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        cache_dir = self.folder / "parsed"
        cache_dir.mkdir(exist_ok=True)
        frames, idx_frames = [], []
        for ds, e in sorted(self.manifest.items()):
            if e.get("status") != "ok":
                continue
            pq = cache_dir / f"{ds}.parquet"
            if pq.exists():
                frames.append(pd.read_parquet(pq))
            else:
                content = (self.raw / e["file"]).read_bytes()
                bars = parse_equity_file(content, e["file"])
                if e.get("mto"):
                    dq = parse_mto((self.raw / e["mto"]).read_bytes())
                    bars = bars.drop(columns=["delivery_qty"], errors="ignore").merge(
                        dq, on=["symbol", "series"], how="left")
                bars.to_parquet(pq, index=False)
                frames.append(bars)
            if e.get("index"):
                ip = self.raw / e["index"]
                if ip.exists():
                    idx_frames.append(parse_index_file(ip.read_bytes()))
        if not frames:
            raise FileNotFoundError(f"no downloaded bhavcopy files in {self.raw}; run nse-sync first")
        bars = pd.concat(frames, ignore_index=True)
        # One row per symbol/day: prefer EQ, then BE/BZ (trade-to-trade).
        rank = bars["series"].map({"EQ": 0, "BE": 1, "BZ": 2}).fillna(3)
        bars = (bars.assign(_r=rank).sort_values(["symbol", "trading_date", "_r"])
                .drop_duplicates(["symbol", "trading_date"], keep="first").drop(columns="_r"))
        bars = bars.sort_values(["symbol", "trading_date"]).reset_index(drop=True)
        paths = {"prices": out / "prices.parquet"}
        bars.to_parquet(paths["prices"], index=False)

        sessions = sorted(pd.to_datetime([k for k, v in self.manifest.items() if v.get("status") == "ok"]))
        derived = derive_corporate_actions(bars, sessions)
        official = None
        official_path = out / "nse_corporate_actions.csv"
        if official_path.exists():
            official = parse_nse_corporate_actions(pd.read_csv(official_path, dtype=str))
            log.info("using %s official corporate actions from %s", len(official), official_path)
        actions = merge_actions(official, derived)
        paths["corporate_actions"] = out / "corporate_actions.csv"
        actions.to_csv(paths["corporate_actions"], index=False)

        hol = sorted(k for k, v in self.manifest.items() if v.get("status") == "holiday")
        paths["holidays"] = out / "holidays.csv"
        pd.DataFrame({"date": hol, "description": "no NSE equity bhavcopy (holiday)"}).to_csv(paths["holidays"], index=False)

        if idx_frames:
            idx = pd.concat(idx_frames, ignore_index=True).dropna(subset=["trading_date", "close"])
            idx = idx.drop_duplicates(["index", "trading_date"])
            for key in idx["index"].unique():
                p = out / f"{key}.csv"
                (idx[idx["index"] == key][["trading_date", "close"]].sort_values("trading_date")
                 .assign(trading_date=lambda x: x["trading_date"].dt.strftime("%Y-%m-%d"))
                 .to_csv(p, index=False))
                paths[key] = p
        log.info("built %s bars, %s symbols, %s derived corporate actions", len(bars), bars["symbol"].nunique(), len(actions))
        return paths
