"""Download company logos once and cache them in data/logos/SYMBOL.png.

Source 1: Wikidata, matched by ISIN (P946) -> logo image (P154), fetched from Wikimedia Commons
as a 128px PNG thumbnail. Source 2: the company's official website (P856) touch icon / favicon.
Only public identifiers (ISINs) are sent. Logos are trademarks of their owners; this local cache is
for personal display only. Files you put in data/logos yourself are never overwritten.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from urllib.parse import quote, urljoin

import httpx
import pandas as pd

log = logging.getLogger(__name__)
import os
import re

SPARQL = "https://query.wikidata.org/sparql"
IMG_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"RIFF", b"\x00\x00\x01\x00")  # png, jpg, gif, webp, ico


def _is_svg(b: bytes) -> bool:
    head = b[:600].lstrip().lower()
    return head.startswith((b"<svg", b"<?xml")) and b"<svg" in b[:2000].lower()


def _is_image(b: bytes) -> bool:
    return len(b) > 100 and (any(b.startswith(m) for m in IMG_MAGIC) or _is_svg(b))


def _ext(b: bytes) -> str:
    if _is_svg(b):
        return ".svg"
    return {b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"GIF8": ".gif", b"RIFF": ".webp"}.get(
        next((m for m in IMG_MAGIC if b.startswith(m)), b""), ".ico")


def wikidata_lookup(isins: list[str], client: httpx.Client) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i in range(0, len(isins), 60):
        vals = " ".join(f'"{x}"' for x in isins[i:i + 60])
        q = ("SELECT ?isin ?logo ?site WHERE { VALUES ?isin { " + vals + " } ?c wdt:P946 ?isin . "
             "OPTIONAL { ?c wdt:P154 ?logo } OPTIONAL { ?c wdt:P856 ?site } }")
        try:
            r = client.get(SPARQL, params={"query": q, "format": "json"})
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Wikidata lookup failed ({exc.__class__.__name__}). Try again later.") from None
        for b in r.json()["results"]["bindings"]:
            d = out.setdefault(b["isin"]["value"], {})
            if "logo" in b:
                d.setdefault("logo", b["logo"]["value"])
            if "site" in b:
                d.setdefault("site", b["site"]["value"])
        time.sleep(1)
    return out


NSE_QID = "Q638740"  # National Stock Exchange of India
_ICON = re.compile(r"<link\b[^>]*>", re.I)


def wikidata_by_ticker(symbols: list[str], client: httpx.Client) -> dict[str, dict]:
    """Companies whose Wikidata 'stock exchange' statement is NSE with this ticker."""
    out: dict[str, dict] = {}
    for i in range(0, len(symbols), 60):
        vals = " ".join(f'"{s}"' for s in symbols[i:i + 60])
        q = ("SELECT ?t ?logo ?site WHERE { VALUES ?t { " + vals + " } ?c p:P414 ?st . ?st ps:P414 wd:" + NSE_QID +
             " ; pq:P249 ?t . OPTIONAL { ?c wdt:P154 ?logo } OPTIONAL { ?c wdt:P856 ?site } }")
        try:
            r = client.get(SPARQL, params={"query": q, "format": "json"})
            r.raise_for_status()
        except httpx.HTTPError:
            continue
        for b in r.json()["results"]["bindings"]:
            if "t" not in b:
                continue
            d = out.setdefault(b["t"]["value"], {})
            if "logo" in b:
                d.setdefault("logo", b["logo"]["value"])
            if "site" in b:
                d.setdefault("site", b["site"]["value"])
        time.sleep(1)
    return out


BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
              "Accept": "text/html,application/xhtml+xml,image/avif,image/webp,image/*,*/*;q=0.8"}


def site_icons(client: httpx.Client, site: str) -> list[str]:
    """Icon URLs declared in the homepage <head>, largest first, then the usual fallbacks."""
    urls: list[tuple[int, str]] = []
    try:
        r = client.get(site, headers=BROWSER_UA)
        if r.status_code == 200 and "html" in r.headers.get("content-type", ""):
            base = str(r.url)
            for tag in _ICON.findall(r.text[:1_500_000]):
                rel = re.search(r'rel=["\']([^"\']+)', tag, re.I)
                href = re.search(r'href=["\']([^"\']+)', tag, re.I)
                if not rel or not href or "icon" not in rel.group(1).lower():
                    continue
                sz = re.search(r'sizes=["\'](\d+)', tag, re.I)
                score = int(sz.group(1)) if sz else (180 if "apple" in rel.group(1).lower() else 32)
                url = urljoin(base, href.group(1).strip())
                if not url.startswith(("http://", "https://")):
                    continue  # data: / javascript: icons etc.
                urls.append((score, url))
    except (httpx.HTTPError, ValueError):
        pass
    ordered = [u for _, u in sorted(urls, key=lambda x: -x[0])]
    return ordered + [urljoin(site, p) for p in ("/apple-touch-icon.png", "/favicon.ico")]


def _clean_name(name: str) -> str:
    n = re.sub(r"\b(limited|ltd\.?|the)\b", " ", name, flags=re.I)
    return re.sub(r"\s+", " ", n).strip(" .,")


def wikidata_by_name(name: str, client: httpx.Client) -> dict:
    """Search Wikidata by company name; accept only entities whose country (P17) is India."""
    try:
        r = client.get("https://www.wikidata.org/w/api.php", params={"action": "wbsearchentities", "search": _clean_name(name),
                                                                     "language": "en", "type": "item", "limit": 5, "format": "json"})
        ids = [x["id"] for x in r.json().get("search", [])]
        if not ids:
            return {}
        q = ("SELECT ?c ?logo ?site WHERE { VALUES ?c { " + " ".join(f"wd:{i}" for i in ids) + " } ?c wdt:P17 wd:Q668 . "
             "OPTIONAL { ?c wdt:P154 ?logo } OPTIONAL { ?c wdt:P856 ?site } }")
        rows = client.get(SPARQL, params={"query": q, "format": "json"}).json()["results"]["bindings"]
    except (httpx.HTTPError, ValueError, KeyError):
        return {}
    by = {}
    for b in rows:
        d = by.setdefault(b["c"]["value"].rsplit("/", 1)[-1], {})
        for k in ("logo", "site"):
            if k in b:
                d.setdefault(k, b[k]["value"])
    for i in ids:  # keep Wikidata's search ranking
        if by.get(i):
            return by[i]
    return {}


def site_variants(site: str) -> list[str]:
    """Official site plus likely Indian-domain variants (Wikidata URLs are often outdated)."""
    m = re.match(r"^https?://(?:www\.)?([^/]+?)\.(com|in|co\.in|org)(/|$)", site)
    out = [site]
    if m:
        base = m.group(1)
        out += [f"https://www.{base}.{tld}/" for tld in ("in", "co.in", "com") if tld != m.group(2)]
    return out[:3]


_STOP = {"ltd", "limited", "the", "of", "and", "&", "india", "co", "company", "corporation", "corp", "inc"}


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in _STOP}


def wikipedia_entity(name: str, client: httpx.Client) -> dict:
    """Wikipedia search -> Wikidata item. Accepted only if every title word is in the company name
    (so 'Apollo Hospitals' matches 'Apollo Hospitals Enterprise', but 'Adani Group' or 'NIFTY 500' don't)."""
    try:
        r = client.get("https://en.wikipedia.org/w/api.php", params={"action": "query", "list": "search", "srsearch": _clean_name(name),
                                                                   "srlimit": 3, "format": "json"}).json()
        target = _words(name)
        for hit in r.get("query", {}).get("search", []):
            tw = _words(hit["title"])
            if not tw or not tw <= target:
                continue
            pp = client.get("https://en.wikipedia.org/w/api.php", params={"action": "query", "titles": hit["title"],
                                                                        "prop": "pageprops", "format": "json"}).json()
            qid = next(iter(pp["query"]["pages"].values())).get("pageprops", {}).get("wikibase_item")
            if not qid:
                continue
            claims = client.get(f"https://www.wikidata.org/wiki/Special:EntityData/{qid}.json").json()["entities"][qid]["claims"]
            val = lambda p: (claims.get(p) or [{}])[0].get("mainsnak", {}).get("datavalue", {}).get("value")  # noqa: E731
            d = {k: v for k, v in (("logo", val("P154")), ("site", val("P856"))) if v}
            if d.get("logo"):
                d["logo"] = "http://commons.wikimedia.org/wiki/Special:FilePath/" + quote(str(d["logo"]).replace(" ", "_"))
            return d
    except (httpx.HTTPError, ValueError, KeyError, StopIteration):
        pass
    return {}


def _get_image(client: httpx.Client, url: str) -> bytes | None:
    try:
        r = client.get(url, headers=None if "wikimedia.org" in url else BROWSER_UA)
    except (httpx.HTTPError, ValueError):  # bad/unsupported URLs on some company sites
        return None
    return r.content if r.status_code == 200 and _is_image(r.content) else None


BROKER_SOURCES = (  # public logo files used by Indian broker apps, keyed by ISIN / NSE symbol (tried in order)
    "https://assets-netstorage.groww.in/stock-assets/logos/{isin}.png",
    "https://assets-netstorage.groww.in/stock-assets/logos2/{sym}.webp",
    "https://images.dhan.co/symbol/{sym}.png",
)
LOW_QUALITY = (".ico", ".gif")


def broker_logo(client: httpx.Client, sym: str, isin: str) -> bytes | None:
    for tpl in BROKER_SOURCES:
        if "{isin}" in tpl and not isin:
            continue
        img = _get_image(client, tpl.format(sym=quote(sym, safe=""), isin=isin))
        if img and len(img) > 300:
            return img
    return None


def fetch_all(equity_csv: str | Path = "data/nse/equity_list.csv", out_dir: str | Path = "data/logos",
              upgrade: bool = True, pause_s: float = 0.15, log_every: int = 100, client: httpx.Client | None = None) -> dict[str, int]:
    """Every NSE company: broker logo files first (sharp, consistent), Wikidata/website as fallback.
    upgrade=True replaces our earlier low-quality favicons (.ico/.gif or < 1.5 KB); replaced files go to out_dir/_old."""
    df = pd.read_csv(equity_csv, dtype=str).fillna("")
    df.columns = [c.strip() for c in df.columns]
    rows = [(r["SYMBOL"].strip().upper(), r.get("ISIN NUMBER", "").strip(), r.get("NAME OF COMPANY", "").strip()) for _, r in df.iterrows()]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    old_dir = out / "_old"
    client = client or httpx.Client(headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124 Safari/537.36 LetsTrade-logo-cache"},
                                    timeout=20, follow_redirects=True)
    have = {p.stem.upper(): p for p in out.iterdir() if p.is_file()}
    stats = {"kept": 0, "new": 0, "upgraded": 0, "missing": 0}
    for i, (sym, isin, _name) in enumerate(rows, 1):
        cur = have.get(sym)
        weak = cur is not None and (cur.suffix.lower() in LOW_QUALITY or cur.stat().st_size < 1500)
        if cur is not None and not (upgrade and weak):
            stats["kept"] += 1
            continue
        img = broker_logo(client, sym, isin)
        if img:
            if cur is not None:
                old_dir.mkdir(exist_ok=True)
                cur.replace(old_dir / cur.name)
            (out / f"{sym}{_ext(img)}").write_bytes(img)
            stats["upgraded" if cur is not None else "new"] += 1
        elif cur is None:
            stats["missing"] += 1
        else:
            stats["kept"] += 1
        if i % log_every == 0:
            log.info("logos %d/%d %s", i, len(rows), stats)
        time.sleep(pause_s)
    return stats


def fetch_logos(companies_csv: str | Path = "data/nse/companies.csv", out_dir: str | Path = "data/logos",
                client: httpx.Client | None = None, pause_s: float = 0.4, limit: int | None = None,
                name_search: bool = True) -> dict[str, int]:
    df = pd.read_csv(companies_csv, dtype=str).fillna("")
    df.columns = [c.strip() for c in df.columns]
    df = df.rename(columns={"SYMBOL": "Symbol", "NAME OF COMPANY": "Company Name", "ISIN NUMBER": "ISIN Code"})
    df = df[["Symbol", "Company Name", "ISIN Code"]]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    client = client or httpx.Client(headers={"User-Agent": (
        f"MarketMind/0.1 (personal research tool; logo cache; {os.environ.get('LOGO_CONTACT', 'no contact')}) httpx")},
        timeout=20, follow_redirects=True)
    have = {p.stem.upper() for p in out.iterdir() if p.is_file()}
    todo = df[~df["Symbol"].str.upper().isin(have)]
    if limit:
        todo = todo.head(limit)
    info = wikidata_lookup(todo["ISIN Code"].str.strip().tolist(), client) if len(todo) else {}
    by_ticker = wikidata_by_ticker(todo["Symbol"].str.strip().tolist(), client) if len(todo) else {}
    stats = {"existing": len(have), "wikidata": 0, "website": 0, "missing": 0}
    for r in todo.itertuples(index=False):
        sym = r.Symbol.strip().upper()
        d = {**by_ticker.get(sym, {}), **info.get(r[2].strip(), {})}
        if not d.get("logo") and not d.get("site") and name_search:
            d = wikidata_by_name(r[1], client) or wikipedia_entity(r[1], client)
            time.sleep(pause_s)
        img, src = None, None
        if d.get("logo"):
            name = d["logo"].rsplit("/", 1)[-1]
            img = _get_image(client, f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(name, safe='%')}?width=128")
            src = "wikidata" if img else None
        if img is None and d.get("site"):
            for site in site_variants(d["site"]):
                for u in site_icons(client, site)[:6]:
                    img = _get_image(client, u)
                    if img:
                        src = "website"
                        break
                if img:
                    break
        if img is None:
            stats["missing"] += 1
            log.info("no logo for %s", sym)
        else:
            (out / f"{sym}{_ext(img)}").write_bytes(img)
            stats[src] += 1
        time.sleep(pause_s)
    return stats
