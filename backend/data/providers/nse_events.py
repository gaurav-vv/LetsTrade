"""NSE events calendar: board meetings (results dates), corporate actions (ex-dates), F&O ban list, market-wide days.

Point-in-time rule: an event only counts as "known" on a day if NSE published it BEFORE that morning
(board meetings use the intimation timestamp; ban lists are published the evening before their trade date).
Files written to data/nse/events/: board_meetings.parquet, corp_actions.parquet, fo_ban.parquet.
Market-wide days (RBI policy, Union Budget, election results) come from configs/market_events.csv (editable).
"""

from __future__ import annotations

import io
import time
from datetime import date, timedelta
from pathlib import Path

import httpx
import pandas as pd

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
      "Accept": "application/json,text/html,*/*", "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.nseindia.com/"}
RESULT_WORDS = ("financial result", "results", "quarterly", "audited", "unaudited")


def _client() -> httpx.Client:
    c = httpx.Client(headers=UA, timeout=60, follow_redirects=True)
    c.get("https://www.nseindia.com/companies-listing/corporate-filings-board-meetings")  # sets the session cookies
    return c


def _chunks(start: date, end: date, days: int = 60):
    d = start
    while d <= end:
        e = min(end, d + timedelta(days=days - 1))
        yield d, e
        d = e + timedelta(days=1)


def _get_json(c: httpx.Client, url: str, tries: int = 3):
    for k in range(tries):
        r = c.get(url)
        if r.status_code == 200 and r.text.strip().startswith(("[", "{")):
            return r.json()
        time.sleep(2 + 3 * k)
        c.get("https://www.nseindia.com/")
    raise RuntimeError(f"NSE returned {r.status_code} for {url}")


def parse_board_meetings(rows: list[dict]) -> pd.DataFrame:
    out = []
    for r in rows:
        purpose = f"{r.get('bm_purpose', '')} {r.get('bm_desc', '')}".lower()
        out.append({"symbol": str(r.get("bm_symbol", "")).strip().upper(),
                    "date": pd.to_datetime(r.get("bm_date"), format="%d-%b-%Y", errors="coerce"),
                    "announced": pd.to_datetime(r.get("bm_timestamp"), format="%d-%b-%Y %H:%M:%S", errors="coerce"),
                    "results": any(w in purpose for w in RESULT_WORDS)})
    df = pd.DataFrame(out, columns=["symbol", "date", "announced", "results"])
    return df.dropna(subset=["date"])


def parse_corp_actions(rows: list[dict]) -> pd.DataFrame:
    out = []
    for r in rows:
        subj = str(r.get("subject", "")).lower()
        kind = "dividend" if "dividend" in subj else "bonus" if "bonus" in subj else "split" if "split" in subj else "other"
        out.append({"symbol": str(r.get("symbol", "")).strip().upper(),
                    "ex_date": pd.to_datetime(r.get("exDate"), format="%d-%b-%Y", errors="coerce"), "kind": kind})
    df = pd.DataFrame(out, columns=["symbol", "ex_date", "kind"])
    return df.dropna(subset=["ex_date"])


def parse_ban(content: bytes, d: date) -> list[str]:
    lines = content.decode("utf-8", "ignore").splitlines()[1:]
    return [ln.split(",", 1)[1].strip().upper() for ln in lines if "," in ln and ln.split(",", 1)[1].strip()]


def sync_events(start: date, end: date, sessions: list[date], out_dir: str | Path = "data/nse/events", log=print) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    c = _client()
    bm, ca = [], []
    for a, b in _chunks(start, end + timedelta(days=45)):  # board meetings up to ~6 weeks ahead (already announced)
        q = f"from_date={a:%d-%m-%Y}&to_date={b:%d-%m-%Y}"
        bm.append(parse_board_meetings(_get_json(c, f"https://www.nseindia.com/api/corporate-board-meetings?index=equities&{q}")))
        ca.append(parse_corp_actions(_get_json(c, f"https://www.nseindia.com/api/corporates-corporateActions?index=equities&{q}")))
        time.sleep(0.6)
    old_bm, old_ca = out / "board_meetings.parquet", out / "corp_actions.parquet"
    if old_bm.exists():
        bm.append(pd.read_parquet(old_bm))
    if old_ca.exists():
        ca.append(pd.read_parquet(old_ca))
    bmd = pd.concat(bm).drop_duplicates(["symbol", "date", "results"]).sort_values(["symbol", "date"])
    cad = pd.concat(ca).drop_duplicates().sort_values(["symbol", "ex_date"])
    bmd.to_parquet(out / "board_meetings.parquet", index=False)
    cad.to_parquet(out / "corp_actions.parquet", index=False)
    log(f"board meetings {len(bmd):,} ({int(bmd['results'].sum()):,} results) · corporate actions {len(cad):,}")
    # F&O ban list (one small CSV per trade date, cached)
    raw = out / "ban_raw"
    raw.mkdir(exist_ok=True)
    ban = []
    for d in sessions:
        p = raw / f"fo_secban_{d:%d%m%Y}.csv"
        if not p.exists():
            r = c.get(f"https://nsearchives.nseindia.com/archives/fo/sec_ban/fo_secban_{d:%d%m%Y}.csv")
            if r.status_code != 200:
                continue
            p.write_bytes(r.content)
            time.sleep(0.25)
        ban += [{"date": pd.Timestamp(d), "symbol": s} for s in parse_ban(p.read_bytes(), d)]
    band = pd.DataFrame(ban, columns=["date", "symbol"])
    if (out / "fo_ban.parquet").exists():
        band = pd.concat([pd.read_parquet(out / "fo_ban.parquet"), band]).drop_duplicates()
    band.to_parquet(out / "fo_ban.parquet", index=False)
    log(f"F&O ban entries {len(band):,} over {band['date'].nunique() if len(band) else 0} days")
    return {"board_meetings": len(bmd), "corp_actions": len(cad), "ban": len(band)}


def refresh_recent(root: str | Path = ".", today: date | None = None, log=print) -> dict:
    """Daily top-up for the live radar: last 10 days + announced meetings ahead, and today's F&O ban list."""
    today = today or date.today()
    return sync_events(today - timedelta(days=10), today, [today], Path(root) / "data/nse/events", log=log)


def market_days(path: str | Path = "configs/market_events.csv") -> pd.DataFrame:
    p = Path(path)
    if not p.exists():
        return pd.DataFrame(columns=["date", "event"])
    df = pd.read_csv(p, comment="#")
    df["date"] = pd.to_datetime(df["date"])
    return df


def event_features(samples: pd.DataFrame, root: str | Path = ".") -> pd.DataFrame:
    """Adds ev_* columns to samples (needs 'symbol' and 'date'). Missing files -> columns are NaN/0."""
    root = Path(root)
    ev = root / "data/nse/events"
    X = samples
    keys = X[["symbol", "date"]].drop_duplicates()
    f = keys.copy()
    bm_p = ev / "board_meetings.parquet"
    if bm_p.exists():
        bm = pd.read_parquet(bm_p)
        bm = bm[bm["results"]].copy()
        bm["date"] = bm["date"].dt.normalize()
        # known by the morning of `date` if announced before 09:00 that day
        m = keys.merge(bm[["symbol", "date", "announced"]].rename(columns={"date": "mdate"}), on="symbol", how="inner")
        known = m["announced"].isna() | (m["announced"] < m["date"] + pd.Timedelta(hours=9))
        m = m[known]
        dd = (m["mdate"] - m["date"]).dt.days
        m = m.assign(dd=dd)
        today = m[m["dd"] == 0].groupby(["symbol", "date"]).size().rename("ev_results_today")
        # results released on the previous 1-3 calendar days (incl. after-hours / weekend) -> reaction day
        prev = m[(m["dd"] < 0) & (m["dd"] >= -3)].groupby(["symbol", "date"]).size().rename("ev_results_prev")
        ahead = m[(m["dd"] > 0) & (m["dd"] <= 20)].groupby(["symbol", "date"])["dd"].min().rename("ev_days_to_results")
        f = f.join(today, on=["symbol", "date"]).join(prev, on=["symbol", "date"]).join(ahead, on=["symbol", "date"])
        f["ev_results_today"] = (f["ev_results_today"].fillna(0) > 0).astype(float)
        f["ev_results_prev"] = (f["ev_results_prev"].fillna(0) > 0).astype(float)
        f["ev_days_to_results"] = f["ev_days_to_results"].fillna(30.0)
    ca_p = ev / "corp_actions.parquet"
    if ca_p.exists():
        ca = pd.read_parquet(ca_p)
        ca = ca.assign(date=ca["ex_date"].dt.normalize())
        ex = ca.groupby(["symbol", "date"]).size().rename("ev_ex_date")
        f = f.join(ex, on=["symbol", "date"])
        f["ev_ex_date"] = (f["ev_ex_date"].fillna(0) > 0).astype(float)
    ban_p = ev / "fo_ban.parquet"
    if ban_p.exists():
        ban = pd.read_parquet(ban_p)
        b = ban.assign(ev_ban=1.0).drop_duplicates(["symbol", "date"]).set_index(["symbol", "date"])["ev_ban"]
        f = f.join(b, on=["symbol", "date"])
        f["ev_ban"] = f["ev_ban"].fillna(0.0)
    md = market_days(root / "configs/market_events.csv")
    if len(md):
        days = set(md["date"].dt.normalize())
        f["m_event_day"] = f["date"].isin(days).astype(float)
    cols = [c for c in f.columns if c.startswith(("ev_", "m_event"))]
    X = X.drop(columns=[c for c in cols if c in X.columns])
    return X.merge(f[["symbol", "date", *cols]], on=["symbol", "date"], how="left")
