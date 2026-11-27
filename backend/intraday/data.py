"""Download and cache 5-minute candles for intraday research.

One parquet per instrument in data/intraday/5min/. Resumable: re-running only fetches days after the
last cached candle. Only regular-session candles (09:15-15:25 bar starts) are kept.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

log = logging.getLogger("marketmind")

INDEX_KEY = "NIFTY"  # stored as data/intraday/5min/NIFTY.parquet


def pick_universe(prices_parquet: str | Path, universe_file: str | Path, n: int = 50) -> list[str]:
    """The n most-traded (median daily turnover, last 250 sessions) stocks of the research universe."""
    uni = [s.strip().upper() for s in Path(universe_file).read_text(encoding="utf-8").split() if s.strip()]
    df = pd.read_parquet(prices_parquet, columns=["symbol", "trading_date", "close", "volume"],
                         filters=[("symbol", "in", uni)])
    df["trading_date"] = pd.to_datetime(df["trading_date"])
    df = df[df["trading_date"] >= df["trading_date"].max() - pd.Timedelta(days=365)]
    turn = (df["close"] * df["volume"]).groupby(df["symbol"]).median().sort_values(ascending=False)
    return turn.head(n).index.tolist()


def clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["t"] = pd.to_datetime(df["t"])
    if df["t"].dt.tz is not None:
        df["t"] = df["t"].dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    hm = df["t"].dt.hour * 100 + df["t"].dt.minute
    df = df[(hm >= 915) & (hm <= 1525)]
    keep = ["t", "open", "high", "low", "close", "volume"]
    for c in keep[1:]:
        df[c] = pd.to_numeric(df.get(c, 0), errors="coerce")
    return df[keep].dropna(subset=["open", "high", "low", "close"]).drop_duplicates("t").sort_values("t").reset_index(drop=True)


def download(neo, symbols: list[str], start: date, end: date, out_dir: str | Path = "data/intraday/5min",
             interval: str = "5min") -> dict[str, int]:
    """Fetch candles for each symbol (plus the NIFTY index) and append to the per-symbol parquet."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tokens = neo.stock_tokens()
    u = neo._underlying(INDEX_KEY)
    targets = [(INDEX_KEY, f"{u.seg}|{u.token}")] + [(s, f"nse_cm|{tokens[s]}") for s in symbols if s in tokens]
    stats: dict[str, int] = {}
    for i, (sym, neosym) in enumerate(targets, 1):
        path = out / f"{sym}.parquet"
        old = pd.read_parquet(path) if path.exists() else None
        a = start
        if old is not None and len(old):
            a = max(start, old["t"].max().date() + timedelta(days=1))
        if a > end:
            stats[sym] = len(old)
            continue
        try:
            new = neo.history(neosym, interval, a, end)
        except Exception as exc:  # noqa: BLE001 - keep going; next run resumes
            log.error("intraday %s: %s", sym, exc)
            stats[sym] = len(old) if old is not None else 0
            continue
        df = clean(new) if len(new) else new
        if old is not None:
            df = pd.concat([old, df], ignore_index=True).drop_duplicates("t").sort_values("t").reset_index(drop=True)
        if len(df):
            df.to_parquet(path, index=False)
        stats[sym] = len(df)
        log.info("intraday %d/%d %s: %d candles", i, len(targets), sym, len(df))
    return stats


def download_indices(neo, keys: list[str], start: date, end: date, out_dir: str | Path = "data/intraday/5min") -> dict[str, int]:
    """5-min candles for option indices (BANKNIFTY, FINNIFTY, MIDCPNIFTY...), saved as IDX_<KEY>.parquet."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stats = {}
    for k in keys:
        u = neo._underlying(k)
        path = out / f"IDX_{k}.parquet"
        old = pd.read_parquet(path) if path.exists() else None
        a = max(start, old["t"].max().date() + timedelta(days=1)) if old is not None and len(old) else start
        if a <= end:
            try:
                new = clean(neo.history(f"{u.seg}|{u.token}", "5min", a, end))
            except Exception as exc:  # noqa: BLE001
                log.error("index %s: %s", k, exc)
                new = pd.DataFrame()
            df = pd.concat([x for x in (old, new) if x is not None and len(x)], ignore_index=True) if (old is not None or len(new)) else new
            if len(df):
                df = df.drop_duplicates("t").sort_values("t").reset_index(drop=True)
                df.to_parquet(path, index=False)
            old = df
        stats[k] = 0 if old is None else len(old)
    return stats


def load(out_dir: str | Path = "data/intraday/5min") -> dict[str, pd.DataFrame]:
    return {p.stem: pd.read_parquet(p) for p in sorted(Path(out_dir).glob("*.parquet")) if not p.stem.startswith("IDX_")}


def load_indices(out_dir: str | Path = "data/intraday/5min") -> dict[str, pd.DataFrame]:
    return {p.stem[4:]: pd.read_parquet(p) for p in sorted(Path(out_dir).glob("IDX_*.parquet"))}
