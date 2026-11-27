"""NSE trading holidays, known in advance.

Sources, all merged:
- data/nse/market_holidays.csv: NSE's official list (https://www.nseindia.com/api/holiday-master?type=trading),
  refreshed by `marketmind nse-holidays` every evening. NSE publishes the whole year in advance.
- configs/market_holidays.csv: a checked-in copy of the same list, used if NSE can't be reached.
- data/nse/holidays.csv: weekdays with no NSE bhavcopy, found after the fact by `nse-sync` (history only).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd

OFFICIAL = "data/nse/market_holidays.csv"
FALLBACK = "configs/market_holidays.csv"
FOUND = "data/nse/holidays.csv"
URL = "https://www.nseindia.com/api/holiday-master?type=trading"


def load(root: str | Path = ".") -> set[str]:
    """Every known holiday as 'YYYY-MM-DD'. Missing or broken files are skipped."""
    out: set[str] = set()
    for rel in (OFFICIAL, FALLBACK, FOUND):
        p = Path(root) / rel
        if p.exists():
            try:
                out |= set(pd.to_datetime(pd.read_csv(p)["date"]).dt.strftime("%Y-%m-%d"))
            except Exception:  # noqa: BLE001 - one bad file must not stop the others
                pass
    return out


def parse_official(js: dict) -> pd.DataFrame:
    """NSE holiday-master JSON -> date, description (equity 'CM' and derivatives 'FO' segments together)."""
    rows = []
    for seg in ("CM", "FO"):
        for r in js.get(seg) or []:
            d = pd.to_datetime(r.get("tradingDate"), format="%d-%b-%Y", errors="coerce")
            if pd.notna(d):
                rows.append({"date": d.strftime("%Y-%m-%d"), "description": str(r.get("description") or "").strip()})
    df = pd.DataFrame(rows, columns=["date", "description"])
    return df.drop_duplicates("date").sort_values("date").reset_index(drop=True)


def fetch_official(root: str | Path = ".") -> pd.DataFrame:
    """Download NSE's official holiday list and save it (keeps the older years already saved)."""
    from backend.data.providers.nse_events import _client, _get_json

    c = _client()
    try:
        new = parse_official(_get_json(c, URL))
    finally:
        c.close()
    if new.empty:
        raise RuntimeError("NSE holiday list came back empty")
    p = Path(root) / OFFICIAL
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        old = pd.read_csv(p, dtype=str)
        new = pd.concat([old[~old["date"].str[:4].isin(set(new["date"].str[:4]))], new]).sort_values("date")
    new.assign(fetched=datetime.now().isoformat(timespec="seconds")).to_csv(p, index=False)
    return new
