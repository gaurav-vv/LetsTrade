"""Kotak Neo market data (read-only).

MarketMind never places orders. This adapter only uses Kotak's market-data endpoints
(quotes, option chain, expiries, historical candles, scrip master), which authenticate
with the consumer key alone - no TOTP/MPIN trading session is ever created, so there is
nothing here that could place, modify or cancel an order. The SDK client is wrapped in
`_ReadOnlyClient`, which refuses every method that isn't on the data whitelist.
"""

from __future__ import annotations

import contextvars
import io
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
import pandas as pd

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
DATA_METHODS = frozenset({"quotes", "expiries", "option_chain", "historical_data", "scrip_master"})
QUOTE_BATCH = 40  # Kotak says "max 50" but rejected batches of exactly 50 live (26 Oct 2026)
NEOSYM = __import__("re").compile(r"^(nse|bse)_(cm|fo)\|[A-Za-z0-9 ]{1,30}$")
# True while serving a user's own request (set by the web app): those Kotak calls jump ahead of background jobs
URGENT: contextvars.ContextVar[bool] = contextvars.ContextVar("neo_urgent", default=False)


@dataclass(frozen=True)
class Underlying:
    key: str
    name: str
    seg: str  # cash/index segment for quotes
    token: str  # Kotak index token (its name)
    fo_seg: str | None = None  # derivatives segment; None = no options
    fo_name: str | None = None


# Order = Groww-style index strip order.
INDICES: list[Underlying] = [
    Underlying("NIFTY", "NIFTY 50", "nse_cm", "Nifty 50", "nse_fo", "NIFTY"),
    Underlying("SENSEX", "SENSEX", "bse_cm", "SENSEX", "bse_fo", "SENSEX"),
    Underlying("BANKNIFTY", "BANK NIFTY", "nse_cm", "Nifty Bank", "nse_fo", "BANKNIFTY"),
    Underlying("MIDCPNIFTY", "MIDCAP SELECT", "nse_cm", "NIFTY MID SELECT", "nse_fo", "MIDCPNIFTY"),
    Underlying("FINNIFTY", "FIN NIFTY", "nse_cm", "Nifty Fin Service", "nse_fo", "FINNIFTY"),
    Underlying("BANKEX", "BANKEX", "bse_cm", "BANKEX", "bse_fo", "BANKEX"),
    Underlying("INDIAVIX", "INDIA VIX", "nse_cm", "INDIA VIX"),
    Underlying("NIFTYNXT50", "NIFTY NEXT 50", "nse_cm", "Nifty Next 50"),
    Underlying("NIFTYIT", "NIFTY IT", "nse_cm", "Nifty IT"),
    Underlying("NIFTY200", "NIFTY 200", "nse_cm", "Nifty 200"),
]
BY_KEY = {u.key: u for u in INDICES}

# range -> (interval, calendar days back, max days per request)
RANGES = {"1D": ("1min", 7, 30), "1W": ("5min", 7, 30), "1M": ("30min", 31, 90),
          "6M": ("D", 183, 180), "1Y": ("D", 366, 180), "3Y": ("W", 1096, 180), "5Y": ("W", 1827, 180)}
MAX_REQUESTS = 12  # per chart load (Kotak per-request range limits)
INTERVAL_LIMIT = {"1min": 30, "3min": 30, "5min": 30, "10min": 60, "15min": 60, "30min": 90, "60min": 90,
                  "D": 180, "W": 180}


class NeoError(RuntimeError):
    pass


class _ReadOnlyClient:
    """Proxy exposing only Kotak's market-data methods."""

    def __init__(self, client: Any):
        object.__setattr__(self, "_c", client)

    def __getattr__(self, name: str):
        if name not in DATA_METHODS:
            raise PermissionError(f"MarketMind is data-only: '{name}' is not allowed")
        return getattr(object.__getattribute__(self, "_c"), name)

    def __setattr__(self, name, value):
        raise PermissionError("read-only client")


def market_open(now: datetime | None = None, holidays: set[str] | None = None) -> bool:
    now = (now or datetime.now(IST)).astimezone(IST)
    if now.weekday() >= 5 or (holidays and now.date().isoformat() in holidays):
        return False
    return (9, 15) <= (now.hour, now.minute) < (15, 30)


def _f(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v


def _ms(ts: str) -> int:
    return int(pd.Timestamp(ts).timestamp() * 1000)


class NeoData:
    """Rate-limited, cached access to Kotak Neo market data."""

    def __init__(self, consumer_key: str | None = None, client: Any | None = None, cache_dir: str | Path = "data/live",
                 min_gap_s: float = 0.35, clock: Callable[[], datetime] | None = None,
                 holidays: set[str] | None = None, http: httpx.Client | None = None):
        self._key = consumer_key or ""
        if client is None:
            if not self._key:
                raise NeoError("NEO_CONSUMER_KEY is not set in .env")
            from neo_api_client import NeoAPI

            client = NeoAPI(consumer_key=self._key, environment="prod")
        self._api = _ReadOnlyClient(client)
        self.cache_dir = Path(cache_dir)
        self.min_gap_s = min_gap_s
        self.clock = clock or (lambda: datetime.now(IST))
        self.holidays = holidays or set()
        self._http = http
        self._lock = threading.Lock()
        self._prio = threading.Condition()
        self._urgent = 0
        self._busy = False
        self._last = 0.0
        self._cache: dict[str, tuple[float, Any]] = {}
        self._tokens: dict[str, str] | None = None

    # ------------------------------------------------------------ plumbing
    def is_open(self) -> bool:
        return market_open(self.clock(), self.holidays)

    def trading_day(self) -> bool:
        d = self.clock().date()
        return d.weekday() < 5 and d.isoformat() not in self.holidays

    def _last_session(self, neosymbol: str, q: dict) -> dict:
        """On weekends/holidays Kotak quotes can carry NSE mock-session prices; use the last real daily candles."""
        def fetch():
            end = self.clock().date()
            return self.history(neosymbol, "D", end - timedelta(days=14), end)

        try:
            df = self._cached(f"ls:{neosymbol}", 3600, 3600, fetch)
        except NeoError:
            return q
        if len(df) < 2:
            return q
        last, prev = df.iloc[-1], df.iloc[-2]
        return {**q, "ltp": float(last.close), "open": float(last.open), "high": float(last.high), "low": float(last.low),
                "prev_close": float(prev.close), "change": float(last.close - prev.close),
                "change_pct": float(last.close / prev.close - 1), "session": last.t.date().isoformat()}

    def _redact(self, s: str) -> str:
        return s.replace(self._key, "***") if self._key else s

    def _call(self, method: str, *args, **kwargs):
        gap = self.min_gap_s * (3 if method == "historical_data" else 1)
        hi = URGENT.get()
        for attempt in range(4):
            # one Kotak call at a time; when it frees up, a user's waiting call (URGENT, set per web request) goes
            # before any background job (radar, bots, cache refresh), so a tap never sits behind a long queue
            with self._prio:
                if hi:
                    self._urgent += 1
                while self._busy or (not hi and self._urgent):
                    self._prio.wait()
                if hi:
                    self._urgent -= 1
                self._busy = True
            try:
                wait = gap - (time.monotonic() - self._last)
                if wait > 0:
                    time.sleep(wait)
                try:
                    r = getattr(self._api, method)(*args, **kwargs)
                except PermissionError:
                    raise
                except Exception as exc:  # noqa: BLE001 - SDK raises many types
                    raise NeoError(self._redact(f"{type(exc).__name__}: {exc}")) from None
                finally:
                    self._last = time.monotonic()
            finally:
                with self._prio:
                    self._busy = False
                    self._prio.notify_all()
            err = self._error(r)
            if err is None:
                return r
            low = err.lower()
            transient = any(s in low for s in ("429", "rate limit", "too many", "consumer key"))
            if not transient or attempt == 3:
                raise NeoError(self._redact(err))
            time.sleep(2.0 * (attempt + 1))
        raise NeoError("unreachable")

    @staticmethod
    def _error(r) -> str | None:
        if isinstance(r, list) or (isinstance(r, str) and r.startswith("https://")):
            return None
        if not isinstance(r, dict):
            return f"unexpected response {type(r).__name__}"
        if r.get("fault"):
            f = r["fault"]
            return f"{f.get('code', '')} {f.get('message', '')}: {f.get('description', '')}".strip()
        if r.get("error") or r.get("Error"):
            return str(r.get("message") or r.get("error") or r.get("Error"))
        if r.get("code") in (429, "429") or str(r.get("status", "")).lower() == "error":
            return f"{r.get('code', '')} {r.get('message') or r.get('error') or ''}".strip()
        return None

    def _cached(self, key: str, ttl_open: float, ttl_closed: float, fn: Callable[[], Any]):
        ttl = ttl_open if self.is_open() else ttl_closed
        hit = self._cache.get(key)
        now = time.monotonic()
        if hit and now - hit[0] < ttl:
            return hit[1]
        val = fn()
        self._cache[key] = (now, val)
        return val

    # ------------------------------------------------------------ quotes
    def _quotes_raw(self, items: list[tuple[str, str]], kind: str = "all") -> list[dict]:
        out: list[dict] = []
        for i in range(0, len(items), QUOTE_BATCH):
            batch = [{"instrument_token": t, "exchange_segment": s} for s, t in items[i:i + QUOTE_BATCH]]
            out.extend(self._call("quotes", instrument_tokens=batch, quote_type=kind))
        return out

    @staticmethod
    def _norm_quote(q: dict) -> dict:
        o = q.get("ohlc") or {}
        ltp, chg = _f(q.get("ltp")), _f(q.get("change"))
        prev = (ltp - chg) if ltp is not None and chg is not None else _f(o.get("close"))
        return {"ltp": ltp, "change": chg, "change_pct": (_f(q.get("per_change")) or 0) / 100 if q.get("per_change") is not None else None,
                "open": _f(o.get("open")), "high": _f(o.get("high")), "low": _f(o.get("low")), "prev_close": prev,
                "volume": _f(q.get("last_volume")), "oi": _f(q.get("open_int")),
                "year_high": _f(q.get("year_high")) or None, "year_low": _f(q.get("year_low")) or None,
                "updated": q.get("lstup_time")}

    def indices(self) -> list[dict]:
        def fetch():
            raw = self._quotes_raw([(u.seg, u.token) for u in INDICES])
            by = {(r.get("exchange"), str(r.get("exchange_token", "")).lower()): r for r in raw}
            out = []
            for u in INDICES:
                r = by.get((u.seg, u.token.lower()))
                if r:
                    q = self._norm_quote(r)
                    if not self.trading_day():
                        q = self._last_session(f"{u.seg}|{u.token}", q)
                    out.append({"key": u.key, "name": u.name, "has_options": u.fo_seg is not None, **q})
            return out

        return self._cached("indices", 3, 900, fetch)

    def index_quote(self, key: str) -> dict:
        u = self._underlying(key)
        for r in self.indices():
            if r["key"] == u.key:
                return r
        raise NeoError(f"no quote for {u.name}")

    def stock_quotes(self, symbols: list[str]) -> dict[str, dict]:
        tokens = self.stock_tokens()
        items = [(s, tokens[s]) for s in symbols if s in tokens]
        if not items:
            return {}
        key = "sq:" + ",".join(sorted(s for s, _ in items))

        def fetch():
            raw = self._quotes_raw([("nse_cm", t) for _, t in items])
            rev = {t: s for s, t in items}
            out = {rev[str(r.get("exchange_token"))]: self._norm_quote(r) for r in raw if str(r.get("exchange_token")) in rev}
            if not self.trading_day() and len(out) <= 5:  # single-stock pages only; avoids long bursts
                out = {s: self._last_session(f"nse_cm|{dict(items)[s]}", q) for s, q in out.items()}
            return out

        return self._cached(key, 1.5, 120, fetch)

    def stock_tokens(self) -> dict[str, str]:
        """NSE symbol -> Kotak instrument token, from the daily scrip master (cached on disk)."""
        if self._tokens is not None:
            return self._tokens
        today = self.clock().date().isoformat()
        p = self.cache_dir / f"scrip_nse_cm_{today}.csv"
        if not p.exists():
            url = self._call("scrip_master", exchange_segment="nse_cm")
            if not isinstance(url, str) or not url.startswith("https://"):
                raise NeoError("unexpected scrip master response")
            http = self._http or httpx.Client(timeout=60)
            content = http.get(url).content
            df = pd.read_csv(io.BytesIO(content), low_memory=False, dtype=str)
            df.columns = [c.strip().rstrip(";") for c in df.columns]
            df = df[df["pGroup"].isin(["EQ", "BE"])][["pSymbol", "pSymbolName", "pTrdSymbol", "pGroup"]]
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            for old in self.cache_dir.glob("scrip_nse_cm_*.csv"):
                old.unlink(missing_ok=True)
            df.to_csv(p, index=False)
        df = pd.read_csv(p, dtype=str)
        df = df.assign(_r=df["pGroup"].map({"EQ": 0, "BE": 1})).sort_values("_r")
        df = df.drop_duplicates("pSymbolName", keep="first")
        self._tokens = dict(zip(df["pSymbolName"].str.upper(), df["pSymbol"]))
        return self._tokens

    def fo_tokens(self) -> dict[str, str]:
        """Kotak scrip-ref key (e.g. 'NIFTY27OCT2628350.00PE') -> neosymbol 'nse_fo|51589', from the daily F&O scrip master."""
        if getattr(self, "_fo_tokens", None) is not None:
            return self._fo_tokens
        today = self.clock().date().isoformat()
        p = self.cache_dir / f"scrip_nse_fo_{today}.csv"
        if not p.exists():
            url = self._call("scrip_master", exchange_segment="nse_fo")
            if not isinstance(url, str) or not url.startswith("https://"):
                raise NeoError("unexpected scrip master response")
            http = self._http or httpx.Client(timeout=120)
            df = pd.read_csv(io.BytesIO(http.get(url).content), low_memory=False, dtype=str)
            df.columns = [c.strip().rstrip(";") for c in df.columns]
            df = df[df["pInstType"].isin(["OPTIDX", "OPTSTK"])][["pScripRefKey", "pSymbol"]]
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            for old in self.cache_dir.glob("scrip_nse_fo_*.csv"):
                old.unlink(missing_ok=True)
            df.to_csv(p, index=False)
        df = pd.read_csv(p, dtype=str)
        self._fo_tokens = {k.strip().upper(): f"nse_fo|{v.strip()}" for k, v in zip(df["pScripRefKey"], df["pSymbol"]) if isinstance(k, str)}
        return self._fo_tokens

    @staticmethod
    def fo_ref_key(underlying: str, expiry: str, strike: float, kind: str) -> str:
        d = datetime.strptime(expiry[:10], "%Y-%m-%d")
        return f"{underlying.upper()}{d:%d}{d.strftime('%b').upper()}{d:%y}{strike:.2f}{kind}"

    def attach_fo_tokens(self, chain: dict) -> dict:
        """Give an end-of-day chain's legs their Kotak neosymbol so prices open the contract chart."""
        try:
            toks = self.fo_tokens()
        except Exception:  # noqa: BLE001 - chain still shows, just not clickable
            return chain
        for s in chain.get("strikes", []):
            for side, kind in (("ce", "CE"), ("pe", "PE")):
                leg = s.get(side)
                if leg and not leg.get("neo"):
                    leg["neo"] = toks.get(self.fo_ref_key(chain["underlying"], chain["expiry"], s["strike"], kind))
        return chain

    # ------------------------------------------------------------ candles
    @staticmethod
    def _underlying(key: str) -> Underlying:
        u = BY_KEY.get(key.upper())
        if u is None:
            raise NeoError(f"unknown index '{key}'")
        return u

    def history(self, neosymbol: str, interval: str, start: date, end: date) -> pd.DataFrame:
        """Historical candles, stitched across Kotak's per-request range limit."""
        step = INTERVAL_LIMIT.get(interval)
        if step is None:
            raise NeoError(f"unsupported interval {interval}")
        frames, a = [], start
        while a <= end:
            b = min(end, a + timedelta(days=step - 1))
            r = self._call("historical_data", neosymbol=neosymbol, interval=interval,
                           from_date=a.isoformat(), to_date=b.isoformat())
            rows = (r.get("data") or {}).get("candles") or []
            if rows:
                cols = ["time", "open", "high", "low", "close", "volume", "oi"][:len(rows[0])]
                frames.append(pd.DataFrame(rows, columns=cols))
            a = b + timedelta(days=1)
        if not frames:
            return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])
        df = pd.concat(frames, ignore_index=True)
        df["t"] = pd.to_datetime(df["time"], format="ISO8601")
        return df.drop_duplicates("t").sort_values("t").reset_index(drop=True)

    def index_candles(self, key: str, rng: str = "1D", interval: str | None = None) -> dict:
        u = self._underlying(key)
        out = self._candles(f"{u.seg}|{u.token}", rng, f"c:{u.key}:{rng}", interval)
        return {"key": u.key, "name": u.name, **out}

    def stock_candles(self, symbol: str, rng: str = "1D", interval: str | None = None) -> dict:
        token = self.stock_tokens().get(symbol.upper())
        if token is None:
            raise NeoError(f"{symbol} not found in Kotak scrip master")
        return {"key": symbol.upper(), "name": symbol.upper(), **self._candles(f"nse_cm|{token}", rng, f"s:{symbol}:{rng}", interval)}

    def contract(self, neosymbol: str, rng: str = "1D", interval: str | None = None) -> dict:
        """Quote + candles for any instrument by Kotak neosymbol, e.g. 'nse_fo|51312' (an option contract)."""
        if not NEOSYM.match(neosymbol):
            raise NeoError("invalid instrument")
        return {"quote": self.contract_quote(neosymbol), "candles": self._candles(neosymbol, rng, f"k:{neosymbol}:{rng}", interval)}

    def contract_quote(self, neosymbol: str) -> dict | None:
        """Latest quote only (cheap; used for live ticks)."""
        if not NEOSYM.match(neosymbol):
            raise NeoError("invalid instrument")
        seg, tok = neosymbol.split("|", 1)
        q = self._cached(f"cq:{neosymbol}", 1.5, 120, lambda: self._quotes_raw([(seg, tok)]))
        return self._norm_quote(q[0]) | {"name": q[0].get("display_symbol")} if q else None

    def contract_quotes(self, neosymbols: list[str]) -> dict[str, dict]:
        """Quotes for many contracts in as few Kotak calls as possible (40 per call): neosymbol -> quote."""
        want = sorted({s for s in neosymbols if NEOSYM.match(s)})
        if not want:
            return {}
        items = [tuple(s.split("|", 1)) for s in want]
        raw = self._cached("cqs:" + ",".join(want), 1.5, 120, lambda: self._quotes_raw(items))
        out = {}
        for r in raw:
            k = f"{r.get('exchange')}|{r.get('exchange_token')}"
            if k in want:
                out[k] = self._norm_quote(r)
        return out

    def _candles(self, neosymbol: str, rng: str, cache_key: str, interval: str | None = None) -> dict:
        if rng not in RANGES:
            raise NeoError(f"unknown range {rng}")
        default, back, _ = RANGES[rng]
        interval = interval or default
        if interval not in INTERVAL_LIMIT:
            raise NeoError(f"unsupported interval {interval}")
        if -(-back // INTERVAL_LIMIT[interval]) > MAX_REQUESTS:
            raise NeoError(f"{interval} candles over {rng} is too much data; pick a larger candle")
        cache_key = f"{cache_key}:{interval}"

        def fetch():
            end = self.clock().date()
            df = self.history(neosymbol, interval, end - timedelta(days=back), end)
            if rng == "1D" and len(df):
                last = df["t"].dt.date.max()
                df = df[df["t"].dt.date == last]
            pts = [{"t": int(r.t.timestamp() * 1000), "open": r.open, "high": r.high, "low": r.low, "close": r.close,
                    "volume": getattr(r, "volume", None)} for r in df.itertuples()]
            return {"range": rng, "interval": interval, "points": pts,
                    "session": pts and datetime.fromtimestamp(pts[-1]["t"] / 1000, IST).date().isoformat()}

        return self._cached(cache_key, 30 if rng == "1D" else 300, 900, fetch)

    # ------------------------------------------------------------ derivatives
    def _fo_underlying(self, key: str) -> Underlying:
        """An option index, or any F&O stock (options on nse_fo with the stock symbol as underlying)."""
        k = key.upper()
        if k in BY_KEY:
            return BY_KEY[k]
        tok = self.stock_tokens().get(k)
        if tok is None:
            raise NeoError(f"unknown underlying '{key}'")
        return Underlying(k, k, "nse_cm", tok, "nse_fo", k)

    def expiries(self, key: str) -> list[str]:
        u = self._fo_underlying(key)
        if not u.fo_seg:
            raise NeoError(f"{u.name} has no options")
        r = self._cached(f"e:{u.key}", 3600, 3600, lambda: self._call("expiries", exchange=u.fo_seg,
                                                                       underlying=u.fo_name, instrument_type="option"))
        today = self.clock().date().isoformat()
        return [e for e in r.get("expiries", []) if e >= today]

    def option_chain(self, key: str, expiry: str | None = None, strikes: int = 20) -> dict:
        u = self._fo_underlying(key)
        if not u.fo_seg:
            raise NeoError(f"{u.name} has no options")
        count = max(10, min(50, (strikes // 10) * 10))

        def fetch():
            r = self._call("option_chain", exchange=u.fo_seg, underlying=u.fo_name, expiry=expiry, count=count)
            return normalize_chain(r)

        return self._cached(f"oc:{u.key}:{expiry}:{count}", 5, 120, fetch)


def _leg(x: dict) -> dict:
    q, oi = x.get("quote") or {}, x.get("oi") or {}
    ltp, pc = _f(q.get("ltp")), _f(q.get("pc"))
    cur, prev = _f(oi.get("cur")), _f(oi.get("prev"))
    return {"symbol": (x.get("inst") or {}).get("symbol"), "neo": (x.get("inst") or {}).get("neoSymbol"), "ltp": ltp,
            "change": (ltp - pc) if ltp is not None and pc is not None else None,
            "change_pct": ((ltp - pc) / pc) if ltp is not None and pc else None,
            "oi": cur, "oi_change": (cur - prev) if cur is not None and prev is not None else None,
            "volume": _f(q.get("vol"))}


def normalize_chain(r: dict) -> dict:
    cd = r.get("common_data") or {}
    rows: dict[float, dict] = {}
    for side, key in (("call", "ce"), ("put", "pe")):
        for x in r.get(side) or []:
            k = _f((x.get("inst") or {}).get("strkPrc"))
            if k is None:
                continue
            rows.setdefault(k, {"strike": k, "ce": None, "pe": None})[key] = _leg(x)
    strikes = [rows[k] for k in sorted(rows)]
    spot = r.get("spot") or {}
    fut = r.get("future") or {}
    ce_oi = sum((s["ce"] or {}).get("oi") or 0 for s in strikes)
    pe_oi = sum((s["pe"] or {}).get("oi") or 0 for s in strikes)
    return {"underlying": cd.get("unlSymbol"), "expiry": cd.get("expiryDt"), "lot_size": _f(cd.get("mktLot")),
            "spot": _f(spot.get("ltp")), "spot_prev_close": _f(spot.get("prevClose")),
            "future": {"symbol": fut.get("symbol"), "ltp": _f(fut.get("ltp")),
                       "neo": fut.get("neoSymbol") or (fut.get("inst") or {}).get("neoSymbol")} if fut else None,
            "strikes": strikes, "total_ce_oi": ce_oi, "total_pe_oi": pe_oi,
            "pcr": (pe_oi / ce_oi) if ce_oi else None, "max_pain": max_pain(strikes)}


def max_pain(strikes: list[dict]) -> float | None:
    """Expiry price at which option writers pay out the least (within the shown strikes)."""
    best, best_k = None, None
    for s in strikes:
        k = s["strike"]
        pay = 0.0
        for t in strikes:
            pay += ((t["ce"] or {}).get("oi") or 0) * max(0.0, k - t["strike"])
            pay += ((t["pe"] or {}).get("oi") or 0) * max(0.0, t["strike"] - k)
        if best is None or pay < best:
            best, best_k = pay, k
    return best_k


def from_env(cache_dir: str | Path = "data/live", holidays: set[str] | None = None) -> NeoData | None:
    """NeoData from .env, or None when NEO_CONSUMER_KEY isn't configured. Without `holidays`, NSE's known holidays are
    loaded from the project folder (cache_dir is <root>/data/live), so no caller can forget them."""
    from dotenv import load_dotenv

    load_dotenv()
    key = (os.environ.get("NEO_CONSUMER_KEY") or "").strip()
    if not key:
        return None
    if holidays is None:
        from backend.data import holidays as hol

        holidays = hol.load(Path(cache_dir).resolve().parents[1])
    return NeoData(consumer_key=key, cache_dir=cache_dir, holidays=holidays)
