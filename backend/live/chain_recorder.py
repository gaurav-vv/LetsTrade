"""Records the live NIFTY / BANKNIFTY option chain every 5 minutes in market hours.

There is no free history of the option chain DURING the day, so we build our own: after 2-3 months this lets us
test intraday chain patterns (fresh call/put writing near the price, PCR swings, IV moves) honestly.
One JSON line per snapshot in data/live/chain/YYYY-MM-DD/{KEY}.jsonl (compact: strike, ltp, oi, volume per side).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

log = logging.getLogger("marketmind")
KEYS = ("NIFTY", "BANKNIFTY")
EVERY_MIN = 5


def compact(chain: dict, now: datetime) -> dict:
    rows = []
    for s in chain.get("strikes") or []:
        r = [s["strike"]]
        for side in ("ce", "pe"):
            x = s.get(side) or {}
            r += [x.get("ltp"), x.get("oi"), x.get("volume")]
        rows.append(r)
    return {"t": now.strftime("%H:%M"), "spot": chain.get("spot"), "expiry": str(chain.get("expiry"))[:10],
            "pcr": chain.get("pcr"), "max_pain": chain.get("max_pain"), "cols": ["strike", "ce_ltp", "ce_oi", "ce_vol", "pe_ltp", "pe_oi", "pe_vol"],
            "rows": rows}


def slot(now: datetime) -> str:
    m = now.hour * 60 + now.minute
    return f"{now.date()}:{m - m % EVERY_MIN}"


def record(neo, root: str | Path, now: datetime, done: set) -> int:
    """Save one snapshot per index per 5-minute slot (idempotent within a slot). Returns how many were written."""
    key = slot(now)
    if key in done:
        return 0
    done.add(key)
    folder = Path(root) / "data/live/chain" / now.date().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    n = 0
    for k in KEYS:
        try:
            ch = neo.option_chain(k, None, 20)
            if ch.get("strikes"):
                with open(folder / f"{k}.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(compact(ch, now), separators=(",", ":")) + "\n")
                n += 1
        except Exception as exc:  # noqa: BLE001 - rate limits etc. must not stop the radar
            log.warning("chain record %s: %s", k, exc)
    return n
