"""News monitor for Indian stocks: NSE corporate announcements (official filings) + Google News headlines.

- NSE: https://www.nseindia.com/api/corporate-announcements (same session-cookie client as nse_events).
- Headlines: Google News RSS search (personal, non-commercial feed use).
Every item gets plain-language tags (results, order win, deal, fund raise, dividend, rating, penalty, ...).
Information only: nothing here is used to trade.
"""

from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx

from backend.core.logging import get_logger

log = get_logger(__name__)
NSE_URL = "https://www.nseindia.com/api/corporate-announcements?index=equities&symbol={sym}"
GN_URL = "https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
TTL = 600            # seconds a symbol's news is cached
MAX_RSS_BYTES = 2_000_000

# (tag, words) -- first match wins for the colour; every matching tag is listed
TAGS = [
    ("results", r"financial result|quarterly result|results? for the (quarter|year)|q[1-4] (fy|results)|earnings|profit|revenue|net loss"),
    ("board meeting", r"board meeting|outcome of board"),
    ("order win", r"order (win|received|worth|from)|bags? .*order|letter of award|contract (win|award)|wins? .*(order|contract)"),
    ("deal", r"acqui|merger|amalgamation|demerger|joint venture|stake (sale|purchase|buy)|takeover|open offer"),
    ("fund raise", r"\bqip\b|preferential|rights issue|fund rais|ncd|debenture|warrant"),
    ("dividend", r"dividend"),
    ("bonus / split", r"\bbonus\b|split|sub-division"),
    ("buyback", r"buy[- ]?back"),
    ("rating", r"credit rating|rating (upgrade|downgrade|reaffirm)|\bcrisil\b|\bicra\b|\bcare ratings\b|target price|\bupgrade|\bdowngrade"),
    ("management", r"resign|appoint|ceo|managing director|cfo|key managerial"),
    ("penalty / legal", r"penalty|fraud|sebi order|show cause|litigation|court|raid|search and seizure|default|insolvency"),
    ("block / bulk deal", r"block deal|bulk deal|promoter (sell|buy|pledge)|pledge"),
    ("investor call", r"analyst|investor meet|con\. call|conference call|earnings call"),
]
_TAG_RE = [(t, re.compile(p, re.I)) for t, p in TAGS]
ROUTINE = re.compile(r"trading window|certificate under sebi|regulation 74|loss of share certificate|duplicate share|"
                     r"newspaper (publication|advertisement)|copy of newspaper|change in rta|esop|esos", re.I)
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
_nse_client = None


def tag(text: str) -> list[str]:
    return [t for t, rx in _TAG_RE if rx.search(text or "")]


def _nse():
    global _nse_client
    if _nse_client is None:
        from backend.data.providers.nse_events import _client

        _nse_client = _client()
    return _nse_client


def announcements(symbol: str, limit: int = 15) -> list[dict]:
    from backend.data.providers.nse_events import _get_json

    global _nse_client
    try:
        rows = _get_json(_nse(), NSE_URL.format(sym=quote(symbol)))
    except Exception:  # noqa: BLE001 - one retry with a fresh session
        _nse_client = None
        rows = _get_json(_nse(), NSE_URL.format(sym=quote(symbol)))
    rows = rows if isinstance(rows, list) else rows.get("data", [])
    out = []
    for r in rows[: limit * 3]:
        title = (r.get("desc") or "").strip()
        text = (r.get("attchmntText") or "").strip()
        try:
            ts = datetime.strptime(r.get("sort_date") or "", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        link = r.get("attchmntFile") or ""
        out.append({"source": "NSE filing", "title": title, "text": text[:300], "ts": ts.isoformat(timespec="minutes"),
                    "link": link if link.startswith("https://nsearchives.nseindia.com/") else None, "id": f"nse:{r.get('seq_id')}",
                    "tags": tag(title + " " + text), "routine": bool(ROUTINE.search(title + " " + text))})
        if len(out) >= limit:
            break
    return out


def headlines(query: str, limit: int = 12, days: int = 7) -> list[dict]:
    r = httpx.get(GN_URL.format(q=quote(query)), timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    if len(r.content) > MAX_RSS_BYTES:
        raise ValueError("news feed too large")
    root = ET.fromstring(r.content)  # noqa: S314 - Google's feed, size-capped; expat guards entity expansion
    cut = datetime.now().astimezone() - timedelta(days=days)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        src = (it.findtext("source") or "").strip()
        try:
            ts = parsedate_to_datetime(it.findtext("pubDate") or "")
        except (TypeError, ValueError):
            continue
        if ts < cut or not link.startswith("https://"):
            continue
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        out.append({"source": src or "News", "title": title, "ts": ts.astimezone().replace(tzinfo=None).isoformat(timespec="minutes"),
                    "link": link, "id": "gn:" + link[-40:], "tags": tag(title), "routine": False})
    out.sort(key=lambda x: x["ts"], reverse=True)
    return out[:limit]


def for_symbol(symbol: str, name: str | None = None) -> dict:
    """Announcements + headlines for one NSE symbol, cached TTL seconds. Never raises (errors are reported)."""
    symbol = symbol.upper()
    with _lock:
        hit = _cache.get(symbol)
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    errors = []
    try:
        ann = announcements(symbol)
    except Exception as exc:  # noqa: BLE001
        log.warning("news nse %s: %s", symbol, exc)
        ann = []
        errors.append("NSE filings unavailable")
    q = f'"{name}"' if name else f"{symbol} share"
    try:
        hl = headlines(q + " share OR stock")
    except Exception as exc:  # noqa: BLE001
        log.warning("news headlines %s: %s", symbol, exc)
        hl = []
        errors.append("headlines unavailable")
    res = {"symbol": symbol, "announcements": ann, "headlines": hl, "errors": errors,
           "fetched": datetime.now().isoformat(timespec="seconds")}
    with _lock:
        _cache[symbol] = (time.time(), res)
    return res
