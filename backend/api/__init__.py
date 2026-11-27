"""Local dashboard API + single-page app.

Read endpoints serve project progress, backtest runs and the research state written by
`marketmind train / replay / daily` (data/state). Write endpoints (journal, decisions)
change only your local SQLite journal.

Security model: binds to 127.0.0.1 and has no login. Write requests must carry the
custom header `X-MarketMind: 1`; browsers can't send custom headers cross-site without
a CORS preflight, which this server never approves, so other websites you visit can't
write to your journal. Do not expose this server to a network.
"""

from __future__ import annotations

import contextvars
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

STATIC = Path(__file__).parent / "static"
_RUN_ID = re.compile(r"^[A-Za-z0-9_.\-]+$")
log = __import__("logging").getLogger("marketmind")
_SYMBOL = re.compile(r"^[A-Z0-9&_.\-]{1,30}$")
RANGES = {"1M": 21, "3M": 63, "6M": 126, "1Y": 252, "3Y": 756, "5Y": 1260, "ALL": None}


def _json_safe(obj):
    """Replace NaN/inf (invalid JSON) and numpy/pandas scalars, recursively."""
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        f = float(obj)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(obj, pd.Timestamp):
        return None if pd.isna(obj) else str(obj.date())
    if obj is pd.NaT:
        return None
    return obj


def describe_action(r: dict) -> dict:
    """Plain-language description of one corporate-action row (price multiplier = ratio_to / ratio_from)."""
    from fractions import Fraction

    src = str(r.get("source") or "")
    detected = src.startswith("derived")
    out = {"date": str(r.get("ex_date")), "action": r.get("action"), "detected": detected,
           "source": "Detected from an overnight price gap" if detected else "NSE corporate-actions file"}
    amount = r.get("amount")
    if r.get("action") == "dividend" and amount == amount and amount:
        return out | {"title": f"Dividend ₹{float(amount):g} per share", "detail": "Prices in charts are not dividend-adjusted."}
    try:
        f = float(r["ratio_to"]) / float(r["ratio_from"])
    except (TypeError, ValueError, ZeroDivisionError, KeyError):
        return out | {"title": str(r.get("action") or "Corporate action"), "detail": ""}
    if "unmatched" in src or f <= 0:
        return out | {"title": f"Price adjustment ×{f:.3f}",
                      "detail": "Not a standard split/bonus ratio: likely a demerger, rights issue or special payout. "
                                "Older prices are scaled so the chart has no false jump."}
    m = Fraction(1 / f).limit_denominator(10)
    p, q = m.numerator, m.denominator
    if q == 1:
        title = f"Split or bonus: {p} shares for every 1" + (f" (1:{p - 1} bonus or {p}-for-1 split)" if p > 1 else "")
    else:
        title = f"Bonus {p - q}:{q} ({p} shares for every {q})"
    return out | {"title": title, "factor": f,
                  "detail": f"Price roughly ×{f:.2f} on the ex-date; your share count goes up by the same ratio, so the value doesn't change. "
                            "Older prices in charts are adjusted."}


def _csv_records(path: Path, limit: int | None = None) -> list[dict]:
    if not path.exists() or path.stat().st_size == 0:
        return []
    df = pd.read_csv(path)
    if limit:
        df = df.head(limit)
    return _json_safe(df.astype(object).where(df.notna(), None).to_dict(orient="records"))


class JournalIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=30)
    side: str = Field(pattern="^(buy|sell)$")
    trade_date: str
    price: float = Field(gt=0)
    qty: int = Field(gt=0)
    fees: float = Field(default=0, ge=0)
    prediction_id: str | None = None
    reason: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=2000)


class LoginIn(BaseModel):
    pin: str = Field(min_length=4, max_length=12)


class PaperOrderIn(BaseModel):
    kind: str = Field(pattern="^(equity|future|option)$")
    side: str = Field(pattern="^(BUY|SELL)$")
    symbol: str = Field(min_length=1, max_length=40)
    qty: int = Field(gt=0, le=1_000_000)
    product: str | None = Field(default=None, pattern="^(CNC|MIS|NRML)$")
    neo: str | None = Field(default=None, max_length=30)
    label: str | None = Field(default=None, max_length=60)
    lot: int = Field(default=1, ge=1, le=100_000)
    expiry: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    underlying: str | None = Field(default=None, max_length=30)
    price_hint: float | None = Field(default=None, gt=0)
    preview: bool = False
    order_type: str = Field(default="MARKET", pattern="^(MARKET|LIMIT|SL|SL-M)$")
    price: float | None = Field(default=None, gt=0)
    trigger: float | None = Field(default=None, gt=0)
    sl: float | None = Field(default=None, gt=0)
    target: float | None = Field(default=None, gt=0)
    strike: float | None = Field(default=None, gt=0)
    modify: str | None = Field(default=None, max_length=40)


class PaperLimitsIn(BaseModel):
    max_loss_trade: float | None = Field(default=None, ge=0, le=1e8)
    daily_loss: float | None = Field(default=None, ge=0, le=1e8)
    max_trades: int | None = Field(default=None, ge=0, le=1000)


class PaperCancelIn(BaseModel):
    id: str = Field(min_length=1, max_length=40)


class PaperResetIn(BaseModel):
    capital: float = Field(default=1_000_000, ge=10_000, le=1e9)


class OctoTurn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    text: str = Field(max_length=6000)


class OctoIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[OctoTurn] = Field(default_factory=list, max_length=30)
    watch: list[str] = Field(default_factory=list, max_length=30)


class DecisionIn(BaseModel):
    prediction_id: str = Field(min_length=4, max_length=64)
    action: str = Field(pattern="^(taken|skipped)$")
    reason: str | None = Field(default="", max_length=500)


def create_app(root: str | Path = ".", runs_dir: str | Path = "runs", state_dir: str | Path = "data/state",
               config_path: str | Path | None = "configs/sample.yaml", neo="env") -> FastAPI:
    """neo: a NeoData instance, None (live data off), or "env" (build from NEO_CONSUMER_KEY in .env)."""
    root = Path(root).resolve()
    runs = (root / runs_dir).resolve()
    state = (root / state_dir).resolve()
    app = FastAPI(title="MarketMind dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    cache: dict = {}
    live: dict = {"neo": neo, "error": None}

    def neo_client():
        if live["neo"] == "env":
            try:
                from backend.data import holidays as hol
                from backend.live.kotak_neo import from_env

                live["neo"] = from_env(root / "data" / "live", hol.load(root))
            except Exception as exc:  # noqa: BLE001
                live["neo"], live["error"] = None, f"{type(exc).__name__}: {exc}"
        if live["neo"] is None:
            raise HTTPException(503, live["error"] or "Live data is off: add NEO_CONSUMER_KEY to .env and restart")
        n = live["neo"]
        if getattr(n, "holidays", None) is not None and time.monotonic() - live.get("hol_t", 0) > 3600:
            from backend.data import holidays as hol

            live["hol_t"] = time.monotonic()  # pick up the evening's new holiday list without a restart
            try:
                n.holidays = hol.load(root) or n.holidays
            except Exception:  # noqa: BLE001
                pass
        return n

    def neo_call(fn):
        from backend.live.kotak_neo import NeoError

        try:
            return _json_safe(fn())
        except NeoError as exc:
            raise HTTPException(502, f"Kotak Neo: {exc}") from None

    # ------------------------------------------------------------ helpers
    memo_store: dict = {}
    memo_lock = threading.Lock()

    def _mtimes(*paths: Path) -> tuple:
        return tuple(p.stat().st_mtime if p.exists() else 0 for p in paths)

    def memo(key, fn, ttl: float = 1e9, deps: tuple = ()):
        """Server-side result cache: reuse while younger than ttl seconds and the dependency files are unchanged."""
        now = time.monotonic()
        hit = memo_store.get(key)
        if hit and now - hit[0] < ttl and hit[1] == deps:
            return hit[2]
        val = fn()
        with memo_lock:
            if len(memo_store) > 400:
                for k, _ in sorted(memo_store.items(), key=lambda kv: kv[1][0])[:100]:
                    memo_store.pop(k, None)
            memo_store[key] = (now, deps, val)
        return val

    pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="neo")
    swr_busy: set = set()

    def swr(key, fn, fresh: float, stale: float):
        """Stale-while-revalidate: answer instantly from the last result (if younger than `stale` s) and refresh it in the
        background once it is older than `fresh` s. Only the very first call waits for Kotak."""
        now = time.monotonic()
        hit = memo_store.get(key)

        def run():
            try:
                val = fn()
                with memo_lock:
                    memo_store[key] = (time.monotonic(), (), val)
                return val
            finally:
                swr_busy.discard(key)

        if hit and now - hit[0] < stale:
            if now - hit[0] > fresh and key not in swr_busy:
                swr_busy.add(key)
                pool.submit(contextvars.copy_context().run, run)  # keeps the "a person is waiting" priority
            return hit[2]
        swr_busy.add(key)
        return run()

    def both(quote_fn, candles_fn, n) -> dict:
        """Fetch the quote and the candles from Kotak at the same time (each is a ~1.5 s round trip)."""
        fq, fc = pool.submit(quote_fn), pool.submit(candles_fn)
        return {"quote": fq.result(), "candles": fc.result(), "market_open": n.is_open()}

    class _Encoded(bytes):
        """Cached, already-encoded JSON body."""

    def json_bytes(obj) -> "_Encoded":
        """Pre-encode JSON once, so cached big responses skip re-serialising on every request."""
        return _Encoded(json.dumps(_json_safe(obj), default=str, separators=(",", ":")).encode())

    def memo_resp(*args, **kw) -> Response:
        # always a NEW Response per request: middleware (gzip) edits response headers in place
        return Response(memo(*args, **kw), media_type="application/json")

    def live_ttl(n, open_s: float, closed_s: float = 600) -> float:
        try:
            return open_s if n.is_open() else closed_s
        except Exception:  # noqa: BLE001
            return open_s

    def read_state_json(name: str, default=None):
        p = state / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

    def features() -> pd.DataFrame | None:
        p = state / "features.parquet"
        if not p.exists():
            return None
        mtime = p.stat().st_mtime
        if cache.get("features_mtime") != mtime:
            df = pd.read_parquet(p)
            df["trading_date"] = pd.to_datetime(df["trading_date"])
            cache["features"] = df.sort_values(["symbol", "trading_date"]).reset_index(drop=True)
            cache["features_mtime"] = mtime
        return cache["features"]

    def any_stock_features(symbol: str) -> pd.DataFrame | None:
        """Price history + indicators for a stock outside the research universe (read from the full NSE file)."""
        key = "any:" + symbol
        if key in cache:
            return cache[key]
        try:
            from backend.backtesting.pipeline import build_features
            from backend.core.config import load_config
            from backend.data.corporate_actions import load_corporate_actions

            cfg = load_config(root / config_path) if config_path else None
            if cfg is None or not (root / cfg.data.prices).exists():
                return None
            bars = pd.read_parquet(root / cfg.data.prices, filters=[("symbol", "==", symbol)])
            if bars.empty:
                return None
            bars["trading_date"] = pd.to_datetime(bars["trading_date"])
            acts = None
            if cfg.data.corporate_actions and (root / cfg.data.corporate_actions).exists():
                acts = load_corporate_actions(root / cfg.data.corporate_actions)
                acts = acts[acts["symbol"] == symbol]
            g = build_features(bars.sort_values("trading_date").reset_index(drop=True), acts)
            g["trading_date"] = pd.to_datetime(g["trading_date"])
        except Exception:  # noqa: BLE001
            return None
        if len(cache) > 200:
            for k in [k for k in cache if str(k).startswith("any:")][:50]:
                cache.pop(k, None)
        cache[key] = g
        return g

    def regimes() -> pd.DataFrame | None:
        p = state / "regimes.parquet"
        if not p.exists():
            return None
        df = pd.read_parquet(p)
        df["trading_date"] = pd.to_datetime(df["trading_date"])
        return df.sort_values("trading_date")

    def ledger():
        from backend.ledger import Ledger

        return Ledger(state / "ledger.db")

    def require_write(request: Request) -> None:
        if request.headers.get("x-marketmind") != "1":
            raise HTTPException(403, "missing X-MarketMind header")
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        if origin and not re.match(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$", origin) and origin.split("://", 1)[-1] != host:
            raise HTTPException(403, "cross-origin writes are not allowed")

    def run_folder(run_id: str) -> Path:
        if not _RUN_ID.match(run_id):
            raise HTTPException(400, "invalid run id")
        folder = (runs / run_id).resolve()
        if folder.parent != runs or not (folder / "run.json").exists():
            raise HTTPException(404, "run not found")
        return folder

    def scan_items() -> dict[str, dict]:
        s = read_state_json("scan.json", {}) or {}
        return {i["symbol"]: i for i in s.get("signals", []) + s.get("watch", [])}

    # ----------------------------------------------------------- progress
    @app.get("/api/progress")
    def progress():
        path = root / "progress.yaml"
        if not path.exists():
            return {"milestones": []}
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {"milestones": []}

    @app.get("/api/status")
    def status():
        f = features()
        model = read_state_json("model/report.json")
        scan = read_state_json("scan.json")
        return _json_safe({
            "has_state": f is not None,
            "data_last_date": str(f["trading_date"].max().date()) if f is not None else None,
            "symbols": int(f["symbol"].nunique()) if f is not None else 0,
            "model": {"name": model.get("chosen_model"), "generated_at": model.get("generated_at"),
                      "gate_open": model.get("gate", {}).get("open")} if model else None,
            "last_scan": scan.get("decision_date") if scan else None,
            "synthetic": "sample" in str(config_path or ""),
            "auth": bool(os.environ.get("LT_PIN_HASH")),
        })

    # --------------------------------------------------------------- home
    @app.get("/api/home")
    def home():
        return memo_resp("home", lambda: json_bytes(_home()), ttl=120, deps=_mtimes(state / "features.parquet", state / "regimes.parquet",
                                                         state / "scan.json", state / "ledger.db"))

    def _home():
        f = features()
        if f is None:
            return {"ready": False}
        last = f["trading_date"].max()
        today = f[f["trading_date"] == last].copy()
        today["turnover"] = today["close"] * today["volume"]
        reg = regimes()
        market = {}
        if reg is not None and len(reg):
            tail = reg.tail(250)
            cur = reg.iloc[-1]
            idx = reg["index"]
            market = {
                "index_level": float(cur["index"]),
                "change_1d": float(idx.iloc[-1] / idx.iloc[-2] - 1) if len(idx) > 1 else None,
                "change_1m": float(idx.iloc[-1] / idx.iloc[-22] - 1) if len(idx) > 22 else None,
                "change_1y": float(idx.iloc[-1] / idx.iloc[-253] - 1) if len(idx) > 253 else None,
                "breadth": cur["breadth"], "volatility": cur["volatility"], "regime": cur["regime"],
                "series": [{"date": str(d.date()), "value": float(v)} for d, v in zip(tail["trading_date"], tail["index"])],
            }

        def mover(r):
            return {"symbol": r["symbol"], "price": r["close"], "change": r["ret_1d"], "turnover": r["turnover"]}

        scan = read_state_json("scan.json", {}) or {}
        know = read_state_json("knowledge.json", {}) or {}
        model = read_state_json("model/report.json", {}) or {}
        paper = read_state_json("paper.json", {}) or {}
        top_k = sorted([r for r in know.get("results", []) if r.get("out_of_sample")],
                       key=lambda r: -(r["out_of_sample"].get("mean_net") or -1))[:6]
        return _json_safe({
            "ready": True,
            "as_of": str(last.date()),
            "market": market,
            "gainers": [mover(r) for _, r in today.sort_values("ret_1d", ascending=False).head(5).iterrows()],
            "losers": [mover(r) for _, r in today.sort_values("ret_1d").head(5).iterrows()],
            "active": [mover(r) for _, r in today.sort_values("turnover", ascending=False).head(5).iterrows()],
            "scan": {"decision_date": scan.get("decision_date"), "gate_open": scan.get("gate_open"),
                     "threshold": scan.get("threshold"), "signals": scan.get("signals", []),
                     "watch": scan.get("watch", [])[:6], "candidates": scan.get("candidates")},
            "knowledge_top": [{"id": r["id"], "name": r["name"], "category": r["category"], "verdict": r["verdict"],
                               "oos_mean": r["out_of_sample"].get("mean_net"),
                               "oos_events": r["out_of_sample"].get("events")} for r in top_k],
            "knowledge_counts": know.get("verdict_counts", {}),
            "model": {"name": model.get("chosen_model"), "verdict": model.get("verdict", []),
                      "gate": model.get("gate", {}).get("threshold"), "test_gate": model.get("test", {}).get("gate")},
            "paper": paper.get("summary", {}),
        })

    # ------------------------------------------------------------- stocks
    @app.get("/api/stocks")
    def stocks():
        return memo_resp("stocks", lambda: json_bytes(_stocks()), deps=_mtimes(state / "features.parquet", state / "scan.json"))

    def _stocks():
        f = features()
        if f is None:
            return []
        items = scan_items()
        out = []
        for sym, g in f.groupby("symbol", sort=True):
            g = g.tail(260)
            r = g.iloc[-1]
            spark = g["adj_close"].tail(60).round(2).tolist()
            it = items.get(sym)
            out.append({
                "symbol": sym, "price": r["close"], "change": r["ret_1d"], "change_1y": r.get("ret_250d"),
                "high_52w": r.get("high_252"), "low_52w": r.get("low_252"), "rsi": r.get("rsi_14"),
                "spark": spark, "setup": it["kind"] if it else None, "probability": it["probability"] if it else None,
                "turnover": float(r["close"] * r["volume"]) if pd.notna(r.get("volume")) else None, "vol_ratio": r.get("vol_ratio_20"), "dist_52w_high": r.get("dist_52w_high"),
                "delivery_pct": r.get("delivery_pct"), "ret_1w": r.get("ret_5d"), "ret_1m": r.get("ret_20d"),
            })
        return _json_safe(out)

    @app.get("/api/stocks/{symbol}")
    def stock(symbol: str, range: str = "1Y"):  # noqa: A002 - query param name
        symbol = symbol.upper()
        if not _SYMBOL.match(symbol):
            raise HTTPException(400, "invalid symbol")
        f = features()
        if f is None:
            raise HTTPException(404, "no data - run `marketmind demo` or `marketmind daily`")
        g = f[f["symbol"] == symbol]
        in_universe = not g.empty
        if g.empty:
            g = any_stock_features(symbol)
        if g is None or g.empty:
            raise HTTPException(404, "unknown symbol")
        n = RANGES.get(range.upper(), 252)
        view = g if n is None else g.tail(n)
        r = g.iloc[-1]
        scan = read_state_json("scan.json", {}) or {}
        know = {k["id"]: k for k in (read_state_json("knowledge.json", {}) or {}).get("results", [])}
        fired = [{"id": k, "name": know.get(k, {}).get("name", k), "verdict": know.get(k, {}).get("verdict"),
                  "category": know.get(k, {}).get("category")}
                 for k in (scan.get("fired_today", {}) or {}).get(symbol, [])]
        try:
            preds = ledger().predictions(symbol=symbol, limit=60)
        except Exception:  # noqa: BLE001 - ledger may not exist yet
            preds = []
        bars = [{"date": str(d.date()), "open": o, "high": h, "low": lo, "close": c, "volume": v,
                 "ema_20": e20, "ema_50": e50, "ema_200": e200}
                for d, o, h, lo, c, v, e20, e50, e200 in zip(
                    view["trading_date"], view["adj_open"], view["adj_high"], view["adj_low"], view["adj_close"],
                    view["adj_volume"], view["ema_20"], view["ema_50"], view["ema_200"])]
        first = view["adj_close"].iloc[0]
        return _json_safe({
            "symbol": symbol, "in_universe": in_universe, "as_of": str(r["trading_date"].date()), "price": r["close"], "change": r["ret_1d"],
            "range": range.upper(), "range_change": float(view["adj_close"].iloc[-1] / first - 1) if first else None,
            "bars": bars,
            "stats": {
                "open": r["open"], "high": r["high"], "low": r["low"], "prev_close": r["close"] / (1 + r["ret_1d"])
                if pd.notna(r["ret_1d"]) else None,
                "high_52w": r.get("high_252"), "low_52w": r.get("low_252"), "volume": r["volume"],
                "avg_turnover_20": r.get("avg_turnover_20"), "rsi_14": r.get("rsi_14"), "atr_pct": r.get("atr_pct"),
                "adx": r.get("adx"), "vol_ratio_20": r.get("vol_ratio_20"), "dist_52w_high": r.get("dist_52w_high"),
                "ret_1m": r.get("ret_20d"), "ret_3m": r.get("ret_60d"), "ret_1y": r.get("ret_250d"),
                "delivery_pct": r.get("delivery_pct"), "regime": r.get("regime"),
            },
            "setup": scan_items().get(symbol),
            "scan_date": scan.get("decision_date"),
            "fired_today": fired,
            "predictions": preds,
        })

    @app.get("/api/options/{key}")
    def options_chain(key: str, expiry: str | None = None):
        """Instant: the last chain (at most a minute old) while a fresh one is built in the background every ~3 s."""
        key = key.upper()
        if not _SYMBOL.match(key):
            raise HTTPException(400, "invalid underlying")
        if expiry and not re.match(r"^\d{4}-\d{2}-\d{2}$", expiry):
            raise HTTPException(400, "expiry must be YYYY-MM-DD")
        n = _neo_or_none()
        open_ = bool(n and n.is_open())
        if expiry and n is not None:  # the nearest expiry shares the warm cache entry with "no expiry given"
            try:
                exps = memo(("exps", key), lambda: n.expiries(key), ttl=600)
                if exps and expiry == exps[0]:
                    expiry = None
            except Exception:  # noqa: BLE001
                pass
        res = swr(("opt", key, expiry, open_), lambda: _options_chain(key, expiry), fresh=3 if open_ else 300, stale=900 if open_ else 3600)
        # fetch the next expiries in the background too, so tapping another expiry chip is instant
        if open_ and n is not None:
            try:
                el = memo(("exps", key), lambda: n.expiries(key), ttl=600) or []
                for e in el[:3]:
                    k2 = ("opt", key, None if e == el[0] else e, open_)
                    if k2 not in memo_store and k2 not in swr_busy:
                        swr_busy.add(k2)

                        def pre(k2=k2, e=e):
                            try:
                                val = _options_chain(key, e)
                                with memo_lock:
                                    memo_store[k2] = (time.monotonic(), (), val)
                            except Exception as exc:  # noqa: BLE001 - only a prefetch
                                log.info("chain prefetch %s %s: %s", key, e, exc)
                            finally:
                                swr_busy.discard(k2)

                        pool.submit(pre)
            except Exception:  # noqa: BLE001
                pass
        return res

    def _options_chain(key: str, expiry: str | None = None):
        """Option chain (live from Kotak in market hours, else NSE end-of-day file) + AI chance of profit per contract."""
        from backend.data.providers.nse_fo import eod_chain
        from backend.intraday import options as opt

        key = key.upper()
        if not _SYMBOL.match(key):
            raise HTTPException(400, "invalid underlying")
        if expiry and not re.match(r"^\d{4}-\d{2}-\d{2}$", expiry):
            raise HTTPException(400, "expiry must be YYYY-MM-DD")
        try:
            n = neo_client()
        except HTTPException:
            n = None
        chain, note, is_open = None, None, bool(n and n.is_open())
        if is_open:
            from backend.live.kotak_neo import NeoError

            try:
                exps = n.expiries(key)
                ex = expiry if expiry in exps else (exps[0] if exps else None)
                c = n.option_chain(key, ex, 30)
                if c.get("strikes"):
                    chain = {**c, "expiries": exps, "source": "live", "expiry": c.get("expiry") or ex}
            except NeoError as exc:
                note = f"Live chain unavailable ({exc}); showing the last end-of-day chain."
        if chain is None:
            chain = memo(("eod", key, expiry), lambda: _eod_with_tokens(key, expiry, n), ttl=900)
            if chain is None:
                raise HTTPException(404, f"no option chain for {key}")
        ai = {"available": False, "reason": "AI chances are shown live between 9:45 and 15:00 on trading days."}
        ob = opt.load_bundle(state)
        if is_open and ob and chain.get("source") == "live":
            is_idx = key in opt.IDX_KEYS
            dists = ob.get("index_dists") if is_idx else ob.get("stock_dists")
            score = None
            try:
                if is_idx and ob.get("index_model"):
                    score = memo(("idxscore", key), lambda: opt.live_index_score(n, key, root, ob), ttl=60)
                else:
                    rad = read_state_json("radar.json") or {}
                    if rad.get("mode") == "live" and rad.get("times"):
                        score = next((c["score"] for c in rad["by_time"][rad["times"][-1]] if c["symbol"] == key), None)
            except Exception as exc:  # noqa: BLE001
                log.warning("options score %s: %s", key, exc)
            if dists:
                ai = opt.annotate_chain(chain, dists, score, opt.avg_daily_range(key, root), n.clock())
                # stocks: prefer the radar's tested range model (uses today's candles) over the plain one
                if not is_idx and ai.get("available"):
                    rad = read_state_json("radar.json") or {}
                    if rad.get("mode") == "live" and rad.get("times"):
                        card = next((c for c in rad["by_time"][rad["times"][-1]] if c["symbol"] == key), None)
                        r = ((card or {}).get("range") or {}).get("close")
                        if r and r.get("80"):
                            ai["range"] = {"50": r["50"], "80": r["80"]}
                if ai.get("range"):
                    chain["range"] = ai["range"]
        rep = read_state_json("options_model.json") or {}
        if is_open and key in ("NIFTY", "BANKNIFTY") and chain.get("source") == "live":
            try:
                from backend.intraday import spike as spk

                sp_ = memo(("spike", key, chain.get("expiry")), lambda: spk.live(n, key, root, state, chain.get("expiry")), ttl=60)
                if sp_ and sp_.get("available"):
                    spk.premium_cone(chain, sp_.get("forecast"), sp_.get("_sig"), state, key, n.clock().replace(tzinfo=None), sp_.get("_sessions_after") or 0)
                chain["spike"] = {k: v for k, v in (sp_ or {}).items() if not k.startswith("_")} or None
            except Exception as exc:  # noqa: BLE001 - extra info only
                log.warning("spike %s: %s", key, exc)
        exam = rep.get("indices" if key in opt.IDX_KEYS else "stocks") or {}
        return _json_safe({"chain": chain, "ai": ai, "note": note, "market_open": is_open,
                           "exam": {k: exam.get(k) for k in ("auc_test", "hit_rate_top10_test", "base_rate_test", "calibration_test", "periods")}})

    @app.get("/api/ranges/score")
    def ranges_score():
        """Live scorecard of the likely ranges: how often the real price ended inside each band, per month."""
        from backend.intraday import range_score

        p = state / range_score.OUT
        sc = memo(("rscore",), lambda: json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}, deps=_mtimes(p))
        return _json_safe(range_score.summary(sc))

    @app.get("/api/fo-radar")
    def fo_radar():
        return memo_resp("fo-radar", lambda: json_bytes(_fo_radar()), deps=_mtimes(state / "fo_model.json", state / "radar.json", state / "fo_strategy.json"))

    def _fo_radar():
        rep = read_state_json("fo_model.json")
        snap = read_state_json("radar.json")
        if rep is None:
            raise HTTPException(404, "no F&O model yet - run `marketmind fo-model`")
        slim = {k: rep.get(k) for k in ("periods", "samples", "symbols", "n_features", "costs_round_trip", "label", "base_rate_test", "gate", "importance")}
        slim["test"] = {k: v for k, v in (rep.get("test") or {}).items()}
        strat = read_state_json("fo_strategy.json")
        if strat:
            strat = {k: strat.get(k) for k in ("periods", "costs_round_trip", "position", "max_per_day", "instrument", "variants",
                                                "chosen", "gate", "before_after")}
        return _json_safe({"model": slim, "radar": snap, "strategy": strat})

    @app.post("/api/fo-radar/refresh")
    def fo_radar_refresh(request: Request):
        """Re-score now (live in market hours, otherwise replay of the last session). Takes ~1-4 minutes live."""
        require_write(request)
        from backend.intraday.radar import snapshot

        try:
            n = neo_client()
        except HTTPException:
            n = None
        try:
            snap = snapshot(root, state, n)
        except RuntimeError as exc:
            raise HTTPException(404, str(exc)) from None
        (state / "radar.json").write_text(json.dumps(_json_safe(snap), default=str), encoding="utf-8")
        return _json_safe({"radar": snap})

    @app.get("/api/paper-live")
    def paper_live():
        """Live paper trading record (radar picks traded on paper with real prices, settled each evening)."""
        from backend.intraday import paper as ptr

        return memo_resp("paper-live", lambda: json_bytes(ptr.report(root, state)),
                         deps=_mtimes(ptr.book_path(root), state / "fo_strategy.json"))

    AI_Q: dict = {}  # last good AI quotes {"s": {sym: q}, "c": {neo: q}, "t": monotonic}, used when Kotak refuses a call

    @app.get("/api/portfolio/ai")
    def portfolio_ai():
        """The AI's live P&L, computed once here (Portfolio shows exactly this): per trade 'total' and 'today', plus
        Today = closed today + today's move on open trades, and Since start. See paper.live_pnl for the rules."""
        from backend.intraday import paper as ptr
        from backend.intraday import paper_extra as pxx

        n = _neo_or_none()
        day = _session_day(n)

        def trades():
            hol = memo(("holidays",), lambda: pxx.holidays(root), ttl=3600)
            return [dict(t, exit_day=ptr.exit_day(t, hol)) for t in ptr.load_book(root)["trades"]]

        ts = memo(("pf-ai-trades",), trades, deps=_mtimes(ptr.book_path(root)))
        syms, neos = ptr.quote_needs(ts, day)

        def quotes():
            sq, cq = {}, {}
            if n is not None and syms:
                try:
                    sq = n.stock_quotes(syms)
                except Exception as exc:  # noqa: BLE001
                    log.warning("ai quotes: %s", exc)
            if n is not None and neos:
                try:
                    cq = n.contract_quotes(neos)
                except Exception as exc:  # noqa: BLE001
                    log.warning("ai contract quotes: %s", exc)
            fresh = time.monotonic() - AI_Q.get("t", -1e9) < 1800
            sq = {**(AI_Q.get("s", {}) if fresh else {}), **{k: v for k, v in sq.items() if v and v.get("ltp")}}
            cq = {**(AI_Q.get("c", {}) if fresh else {}), **{k: v for k, v in cq.items() if v and v.get("ltp")}}
            AI_Q.update(s=sq, c=cq, t=time.monotonic())
            return sq, cq

        sq, cq = swr(("pf-ai-q", tuple(syms), tuple(neos)), quotes, fresh=1, stale=30) if n is not None else memo(("pf-ai-q", tuple(syms), tuple(neos)), quotes, ttl=60)
        out = ptr.live_pnl(ts, sq, cq, day)
        return _json_safe(out | {"market_open": bool(n and n.is_open()), "live": n is not None})

    # ----------------------------------------------------------- manual paper trading (Buy / Sell buttons)
    def _neo_or_none():
        try:
            return neo_client()
        except HTTPException:
            return None

    def _last_close(sym: str):
        f = features()
        if f is None:
            return None
        g = f[f["symbol"] == sym]
        return float(g["close"].iloc[-1]) if len(g) else None

    LAST_PX: dict = {}  # inst_key -> (price, monotonic time): the last real live price, used when Kotak refuses a call
    PREV_PX: dict = {}  # inst_key -> (date, previous session close) from the last good quote

    def _pt_prices(items: list[dict], n) -> dict:
        """inst_key -> current price for positions/orders (live quote; if Kotak fails, the last live price from the
        past 30 min; else last close; else None = the app shows the trade price marked "(last)").
        Also remembers each instrument's previous close in PREV_PX (for today's P&L)."""
        from backend.live import papertrade as pt

        out: dict = {}
        eq = sorted({i["symbol"] for i in items if i["kind"] == "equity"})
        neos = sorted({i["neo"] for i in items if i["kind"] != "equity" and i.get("neo")})
        quotes, cq = {}, {}
        # live prices with at most a few seconds' delay and no waiting: the last answer comes back at once and a fresh
        # one is fetched in the background (a person is usually watching this, so those calls go first at Kotak)
        if n is not None and eq:
            try:
                quotes = swr(("ptq", tuple(eq[:100])), lambda: n.stock_quotes(eq[:100]), fresh=1, stale=5)
            except Exception as exc:  # noqa: BLE001
                log.warning("paper quotes: %s", exc)
        if n is not None and neos:
            try:
                cq = swr(("ptc", tuple(neos)), lambda: n.contract_quotes(neos), fresh=1, stale=5)
            except Exception as exc:  # noqa: BLE001
                log.warning("paper contract quotes: %s", exc)
        now_m = time.monotonic()
        today = _pt_now(n).date().isoformat()
        for i in items:
            k = pt.inst_key(i)
            qd = (quotes.get(i["symbol"]) or {}) if i["kind"] == "equity" else ((cq.get(i.get("neo")) or {}) if i.get("neo") else {})
            px = qd.get("ltp")
            if qd.get("prev_close"):
                PREV_PX[k] = (today, float(qd["prev_close"]))
            if px:
                LAST_PX[k] = (float(px), now_m)
            else:
                lp = LAST_PX.get(k)
                px = lp[0] if lp and now_m - lp[1] < 1800 else None
                if px is None and i["kind"] == "equity" and n is None:
                    px = _last_close(i["symbol"])
            out[k] = float(px) if px else None
        return out

    def _pt_now(n):
        from datetime import datetime

        return n.clock().replace(tzinfo=None) if n is not None else datetime.now()

    def _session_day(n) -> str:
        """The trading session 'today' refers to: today on a market day, else the last session (weekends, holidays)."""
        from backend.intraday import paper_extra as pxx

        hol = memo(("holidays",), lambda: pxx.holidays(root), ttl=3600)
        return pxx.last_session(_pt_now(n).date(), hol).isoformat()

    def _pt_day(book: dict, s: dict, prices: dict, n) -> dict:
        """Your P&L for the session: per position and in total (see papertrade.day_pnl). If a carried position has no
        previous close yet, the total falls back to 'value now - value at the first look today'."""
        from backend.live import papertrade as pt

        day = _session_day(n)
        today = _pt_now(n).date().isoformat()
        held0, _ = pt.positions([o for o in book["orders"] if o["ts"][:10] < day])
        need = [p for k, p in held0.items() if p["qty"] and (PREV_PX.get(k) or ("",))[0] != today]
        if need:  # carried positions closed today are not in the open list; fetch their previous close too
            _pt_prices(need, n)
        prevs = {k: v[1] for k, v in PREV_PX.items() if v[0] == today}
        dp = pt.day_pnl(book, prices, prevs, day)
        start = pt.ensure_day(root, s["equity"], _pt_now(n))
        exact = dp["total"] is not None
        return {"day": day, "total": dp["total"] if exact else round(s["equity"] - start["start_equity"], 2), "exact": exact, "by_key": dp["by_key"]}

    @app.get("/api/papertrade")
    def papertrade_book():
        from backend.live import papertrade as pt

        n = _neo_or_none()
        try:
            pt.process(root, lambda items: _pt_prices(items, n), _pt_now(n), bool(n and n.is_open()))
        except Exception as exc:  # noqa: BLE001 - never break the page
            log.warning("paper engine: %s", exc)
        book = pt.load(root)
        if pt.due_square_offs(book, _pt_now(n)):
            pt.square_off(root, lambda p: _pt_prices([p], n).get(p["key"]), _pt_now(n))
            book = pt.load(root)
        pos, _ = pt.positions(book["orders"])
        prices = _pt_prices([p for p in pos.values() if p["qty"]], n)
        s = pt.summary(book, prices)
        dd = _pt_day(book, s, prices, n)
        for p in s["positions"]:
            p["day_pnl"] = dd["by_key"].get(p["key"])
        risk = {"limits": pt.get_limits(book), "day_pnl": dd["total"], "day_exact": dd["exact"], "day": dd["day"],
                "booked_today": round(sum(v for k, v in dd["by_key"].items() if v is not None and not (pos.get(k) or {}).get("qty")), 2),
                "trades_today": pt.trades_today(book, _pt_now(n))}
        return _json_safe(s | {"market_open": bool(n and n.is_open()), "live": n is not None, "risk": risk})

    def _day_pnl(n) -> float:
        """Today's paper P&L (same as the Portfolio page), cached 5 s for the order previews."""
        from backend.live import papertrade as pt

        def calc():
            book = pt.load(root)
            pos, _ = pt.positions(book["orders"])
            prices = _pt_prices([p for p in pos.values() if p["qty"]], n)
            return _pt_day(book, pt.summary(book, prices), prices, n)["total"]

        return memo(("pt_daypnl",), calc, ttl=5)

    @app.post("/api/papertrade/limits")
    def papertrade_limits(body: PaperLimitsIn, request: Request):
        """Your own risk limits for paper orders (max loss per trade, daily loss limit, trades per day)."""
        require_write(request)
        from backend.live import papertrade as pt

        try:
            return {"limits": pt.set_limits(root, body.model_dump())}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    def _tm_candles(sym: str, n):
        """5-min history for the Time Machine: the cached F&O / index file, else fetched from Kotak (memo 6 h)."""
        import pandas as pd

        from backend.intraday import options as opt

        sym = sym.upper()
        p = root / "data/intraday/5min" / (f"IDX_{sym}.parquet" if sym in opt.IDX_KEYS else f"{sym}.parquet")
        if p.exists():
            return memo(("tmc", sym, p.stat().st_mtime), lambda: pd.read_parquet(p, columns=["t", "open", "high", "low", "close"]), ttl=3600)
        if n is None:
            return None

        def fetch():
            from datetime import timedelta

            from backend.intraday import data as idata

            tok = n.stock_tokens().get(sym)
            if not tok:
                return None
            end = _pt_now(n).date()
            return idata.clean(n.history(f"nse_cm|{tok}", "5min", end - timedelta(days=100), end))

        return memo(("tmc_live", sym), fetch, ttl=6 * 3600)

    @app.get("/api/timemachine")
    def timemachine(kind: str, symbol: str, side: str, entry: float, stop: float | None = None, target: float | None = None,
                    underlying: str | None = None, strike: float | None = None, expiry: str | None = None, opt_type: str | None = None):
        """Odds for a plan for the rest of today: 10,000 replays from the last 59 sessions + the same plan on those days."""
        from backend.live import timemachine as tmm

        if kind not in ("equity", "future", "option") or side not in ("BUY", "SELL") or not (0 < entry < 1e7):
            raise HTTPException(400, "bad plan")
        base = (underlying or symbol).upper() if kind != "equity" else symbol.upper()
        if not _SYMBOL.match(base) or (expiry and not re.match(r"^\d{4}-\d{2}-\d{2}$", expiry)):
            raise HTTPException(400, "invalid instrument")
        n = _neo_or_none()
        now = _pt_now(n)
        c = _tm_candles(base, n)
        if c is None or len(c) < 1000:
            return {"available": False, "reason": "no 5-minute history for this instrument"}
        key = ("tm", kind, base, side, round(entry, 2), stop, target, strike, expiry, opt_type, now.strftime("%H%M"))
        if kind == "option":
            if opt_type not in ("CE", "PE") or not strike:
                return {"available": False, "reason": "option type / strike missing"}
            from backend.intraday import options as opt

            def under_px():
                if n is not None:
                    try:
                        if base in opt.IDX_KEYS:
                            u = n._underlying(base)
                            q = n.contract_quote(f"{u.seg}|{u.token}")
                        else:
                            q = n.stock_quotes([base]).get(base)
                        if q and q.get("ltp"):
                            return float(q["ltp"])
                    except Exception:  # noqa: BLE001
                        pass
                return float(c.sort_values("t")["close"].iloc[-1])

            r = memo(key, lambda: tmm.odds_option(c, now, side, opt_type, float(strike), entry, under_px(),
                                                  tmm.sessions_after(now.date(), expiry), stop, target), ttl=120)
        else:
            r = memo(key, lambda: tmm.odds(c, now, side, entry, stop, target), ttl=120)
        if not stop and not target and r.get("available"):
            r = r | {"suggest": tmm.suggest(r, entry, side == "BUY")}
        return _json_safe(r)

    @app.get("/api/news/{symbol}")
    def stock_news(symbol: str):
        """NSE filings + headlines for one stock (cached 10 min). Information only."""
        from backend.data.providers import news

        sym = symbol.upper()
        if not _SYMBOL.match(sym):
            raise HTTPException(400, "invalid symbol")
        name = (memo(("cos_names",), _companies, ttl=3600).get(sym) or {}).get("name")
        return _json_safe(news.for_symbol(sym, name))

    @app.get("/api/papertrade/events")
    def papertrade_events(watch: str | None = None):
        """Pop-up feed: stop / target fills, square-offs, expiries, the 15:10 flat-by-close reminder, price leaving its
        80% range, and today's NSE filings for stocks you hold or watch."""
        from datetime import datetime

        from backend.data.providers import news
        from backend.live import papertrade as pt

        n = _neo_or_none()
        now = _pt_now(n)
        book = pt.load(root)
        out = list(reversed(book.get("events", [])[-30:]))
        pos = [p for p in pt.positions(book["orders"])[0].values() if p["qty"]]
        hm = now.hour * 100 + now.minute
        today = now.date().isoformat()
        mis = [p for p in pos if p["product"] == "MIS"]
        if mis and 1510 <= hm < 1520:
            out.insert(0, {"id": f"flat:{today}", "ts": now.isoformat(timespec="seconds"), "kind": "flat",
                           "text": f"⏰ {len(mis)} intraday position{'s' if len(mis) > 1 else ''} will be squared off at 15:20 (flat by close)"})
        # price leaving its 80% range to 15:15 (radar, live) for stocks / stock futures you hold
        rad = read_state_json("radar.json") or {}
        if rad.get("mode") == "live" and rad.get("times") and pos and n is not None and n.is_open():
            cards = {c_["symbol"]: c_ for c_ in rad["by_time"][rad["times"][-1]]}
            names = sorted({(p["symbol"] if p["kind"] == "equity" else (p.get("underlying") or "")).upper() for p in pos if p["kind"] != "option"} & set(cards))
            if names:
                q = memo(("ev_q", tuple(names)), lambda: n.stock_quotes(names), ttl=10)
                for s_ in names:
                    r80 = ((cards[s_].get("range") or {}).get("close") or {}).get("80")
                    ltp = (q.get(s_) or {}).get("ltp")
                    if r80 and ltp and not (r80[0] <= ltp <= r80[1]):
                        way = "above" if ltp > r80[1] else "below"
                        out.insert(0, {"id": f"range:{today}:{s_}:{way}", "ts": now.isoformat(timespec="seconds"), "kind": "range",
                                       "text": f"↕ {s_} is {way} its 80% range for today (₹{r80[0]:,.0f}–₹{r80[1]:,.0f}), now ₹{ltp:,.2f}: an unusual move"})
        # today's NSE filings for held + watched stocks (cached 10 min per stock)
        syms = {p["symbol"].upper() for p in pos if p["kind"] == "equity"} | {(p.get("underlying") or "").upper() for p in pos if p["kind"] != "equity"}
        if watch:
            syms |= {s_ for s_ in watch.upper().split(",")[:20] if _SYMBOL.match(s_)}
        syms = sorted(s_ for s_ in syms if s_ and _SYMBOL.match(s_) and s_ not in ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"))[:25]
        for s_ in syms:
            try:
                nw = news.for_symbol(s_)
            except Exception:  # noqa: BLE001
                continue
            for a in nw["announcements"]:
                if a["ts"][:10] == today and not a["routine"] and a["tags"]:  # only filings that usually move a stock
                    out.append({"id": a["id"], "ts": a["ts"], "kind": "news", "symbol": s_,
                                "text": f"📰 {s_}: {a['title']}" + (f" ({', '.join(a['tags'])})" if a["tags"] else "")})
        return _json_safe({"events": out[:60], "now": datetime.now().isoformat(timespec="seconds")})

    @app.post("/api/papertrade/order")
    def papertrade_order(o: PaperOrderIn, request: Request):
        """Paper order only: filled at the live price into a local file. Never sent to any broker."""
        require_write(request)
        from backend.live import papertrade as pt

        n = _neo_or_none()
        d = o.model_dump()
        if d["kind"] == "equity" and not _SYMBOL.match(d["symbol"].upper()):
            raise HTTPException(400, "invalid symbol")
        if d.get("neo") and not re.match(r"^[a-z_]{2,12}\|[0-9]{1,12}$", d["neo"]):
            raise HTTPException(400, "invalid contract")
        try:
            d = pt.validate(d)
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from None
        live_px = _pt_prices([d], n).get(pt.inst_key(d))
        is_open = bool(n and n.is_open())
        ltp = live_px or o.price_hint
        full = o.model_dump() | d
        try:
            r = pt.submit(root, full, ltp, is_open=bool(is_open and live_px), now=_pt_now(n), preview=o.preview, day_pnl=_day_pnl(n))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        row = r["order"]
        # flat fields kept for older callers (price, qty, charges, after_hours)
        price = row.get("price") if r["status"] == "filled" else (row.get("price") or row.get("trigger") or ltp)
        return _json_safe(r | {"price": price, "qty": row["qty"], "ltp": ltp, "after_hours": not (is_open and live_px),
                               "market_open": is_open, "price_source": "live" if live_px and is_open else "last price"})

    def paper_tick() -> int:
        """Check pending paper orders against live prices (called every few seconds by `marketmind dashboard`)."""
        from backend.live import papertrade as pt

        n = _neo_or_none()
        if n is None or not n.is_open():
            return 0
        if (pt.load(root).get("day") or {}).get("date") != _pt_now(n).date().isoformat():
            try:
                _day_pnl(n)  # records the portfolio value at the start of the session
            except Exception as exc:  # noqa: BLE001
                log.warning("paper day start: %s", exc)
        if not pt.load(root).get("pending"):
            return 0
        return pt.process(root, lambda items: _pt_prices(items, n), _pt_now(n), True)

    app.state.paper_tick = paper_tick

    @app.post("/api/papertrade/cancel")
    def papertrade_cancel(body: PaperCancelIn, request: Request):
        require_write(request)
        from backend.live import papertrade as pt

        if not pt.cancel(root, body.id, _pt_now(_neo_or_none())):
            raise HTTPException(404, "order not open any more")
        return {"ok": True}

    @app.get("/api/papertrade/quote")
    def papertrade_quote(kind: str, symbol: str, neo: str | None = None):
        """Live price for the order ticket (stock or F&O contract)."""
        n = _neo_or_none()
        item = {"kind": kind, "symbol": symbol.upper(), "neo": neo, "product": "MIS"}
        if kind == "equity" and not _SYMBOL.match(item["symbol"]):
            raise HTTPException(400, "invalid symbol")
        if neo and not re.match(r"^[a-z_]{2,12}\|[0-9]{1,12}$", neo):
            raise HTTPException(400, "invalid contract")
        from backend.live import papertrade as pt

        px = _pt_prices([item], n).get(pt.inst_key(item))
        return {"ltp": px, "market_open": bool(n and n.is_open())}

    @app.post("/api/papertrade/reset")
    def papertrade_reset(body: PaperResetIn, request: Request):
        require_write(request)
        from backend.live import papertrade as pt

        try:
            pt.reset(root, body.capital)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return {"ok": True}

    @app.get("/api/ipo")
    def ipo_list():
        """Open / upcoming / recent IPOs from NSE + unofficial GMP. Cached 15 minutes."""
        from backend.data.providers import ipo as ipo_p

        def build():
            nse = cache.setdefault("ipo_nse", ipo_p.NSE())
            items = ipo_p.list_ipos(nse)
            gmp_ok = True
            try:
                gm = ipo_p.fetch_gmp()
            except Exception as exc:  # noqa: BLE001 - GMP is optional
                log.warning("gmp: %s", exc)
                gm, gmp_ok = [], False
            items = ipo_p.merge_gmp(items, gm)
            # SME / unlisted-on-NSE IPOs that only appear in the GMP table
            have = {ipo_p.norm(i.get("name") or "") for i in items}
            extra = [{"symbol": None, "name": g["name"], "status": (g["status_hint"] or "upcoming").lower(), "board": g["board"],
                      "gmp": g["gmp"], "price_hi": g["price"], "gmp_pct": g["gain_pct"], "dates": g["dates"],
                      "est_listing": (g["price"] + g["gmp"]) if g["price"] and g["gmp"] is not None else None}
                     for g in gm if g["key"] not in have and (g["status_hint"] or "") in ("Upcoming", "Open", "Closed", "Allotted")]
            # lot size for live issues (NSE detail, cached 6 h per IPO)
            for it in items:
                if it.get("symbol") and it.get("status") in ("open", "upcoming", "allotment") and it.get("gmp") is not None:
                    try:
                        det = memo(("ipo-lot", it["symbol"]), lambda it=it: ipo_p.detail(nse, it["symbol"], it.get("series") or "EQ"), ttl=21600)
                        it["lot"] = det.get("lot")
                    except Exception as exc:  # noqa: BLE001 - profit per share still shown
                        log.warning("ipo lot %s: %s", it["symbol"], exc)
            # our own GMP log -> later: how far real listings were from GMP
            glog = ipo_p.record_gmp(state, items, time.strftime("%Y-%m-%d"))
            prices_p = root / "data" / "nse" / "prices.parquet"
            firsts = ipo_p.first_days(prices_p, [i.get("symbol") for i in items] + list(glog))
            track = ipo_p.gmp_track(glog, firsts)
            err = (track["p25"], track["p75"]) if track["n"] >= ipo_p.MIN_TRACK else None
            for it in items + extra:
                if it.get("status") != "listed":
                    it["profit"] = ipo_p.est_profit(it.get("price_hi"), it.get("gmp"), it.get("lot"), err)
            return {"items": items + extra, "gmp_source": ipo_p.GMP_URL if gmp_ok else None,
                    "gmp_track": track, "recent": ipo_p.recent_listings(items, firsts),
                    "generated": time.strftime("%Y-%m-%d %H:%M")}

        try:
            return memo_resp("ipo", lambda: json_bytes(build()), ttl=900)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"NSE IPO data unavailable: {exc}") from None

    @app.get("/api/ipo/{symbol}")
    def ipo_detail(symbol: str, series: str = "EQ"):
        from backend.data.providers import ipo as ipo_p

        sym = symbol.upper()
        if not _SYMBOL.match(sym) or series not in ("EQ", "SME", "BE"):
            raise HTTPException(400, "invalid symbol")
        try:
            return memo_resp(("ipo-d", sym, series), lambda: json_bytes(ipo_p.detail(cache.setdefault("ipo_nse", ipo_p.NSE()), sym, series)), ttl=1800)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"NSE IPO detail unavailable: {exc}") from None

    # ----------------------------------------------------------- Octo AI (text chat, paper only)
    OCTO_STOP = {"THE", "AND", "FOR", "ALL", "BUY", "SELL", "HOW", "WHAT", "WHY", "WHO", "NOW", "TODAY", "IPO", "GMP", "KYA", "HAI", "AAJ",
                 "KAISA", "KAISE", "MERA", "MERE", "MUJHE", "BATAO", "NIFTY", "SENSEX", "BANKNIFTY", "EXIT", "HOLD", "STOP", "LOSS", "PROFIT",
                 "TARGET", "SHOULD", "WILL", "CAN", "YOU", "ARE", "THIS", "THAT", "WITH", "HALF", "PAPER", "TRADE", "TRADES", "MARKET", "PRICE",
                 "RANGE", "OCTO", "BOT", "BOTS", "AND", "NOT", "YES", "OKAY", "PLEASE", "SHARE", "SHARES", "STOCK", "STOCKS", "OPTION", "OPTIONS"}

    def _octo_symbols(msg: str, held: set[str], watch: list[str]) -> list[str]:
        f = features()
        known = set(f["symbol"].unique()) if f is not None else set()
        try:
            known |= set(memo(("cos_names",), _companies, ttl=3600))
        except Exception:  # noqa: BLE001
            pass
        said = [t.upper() for t in re.findall(r"[A-Za-z][A-Za-z0-9&\-]{2,19}", msg)]
        out: list[str] = []
        for s_ in [*said, *sorted(held), *watch]:
            s_ = s_.upper()
            if s_ in known and s_ not in OCTO_STOP and _SYMBOL.match(s_) and s_ not in out:
                out.append(s_)
        return out[:8]

    def _octo_data(msg: str, watch: list[str]) -> tuple[str, dict]:
        """Compact facts for Octo (everything the app already shows). Returns (text, your positions by key)."""
        from backend.intraday import paper as ptr

        n = _neo_or_none()
        now = _pt_now(n)
        is_open = bool(n and n.is_open())
        L = [f"Now: {now:%a %d %b %Y %H:%M} IST. Market {'OPEN' if is_open else 'CLOSED'}."]
        f2 = lambda x, d=2: "–" if x is None else f"{x:,.{d}f}"  # noqa: E731
        pc = lambda x: "–" if x is None else f"{x * 100:+.2f}%"  # noqa: E731
        # indices (+ tested 80% range to 15:15 while the market is open)
        if n is not None:
            try:
                idx = memo(("octo_idx",), n.indices, ttl=20)
                L.append("Indices: " + "; ".join(f"{r['name']} {f2(r.get('ltp'))} ({pc(r.get('change_pct'))})" for r in idx
                                                 if r["key"] in ("NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "INDIAVIX")))
            except Exception as exc:  # noqa: BLE001
                log.warning("octo indices: %s", exc)
        if is_open and re.search(r"nifty|index|market|strangle|bazaar|bazar|spike|risk", msg, re.I):
            for k in ("NIFTY", "BANKNIFTY"):
                try:
                    ch = memo(("octo_chain", k), lambda k=k: options_chain(k), ttl=120).get("chain") or {}
                    rg = ch.get("range") or {}
                    if rg.get("80"):
                        L.append(f"{k} likely range to 15:15 (tested): 80% {f2(rg['80'][0], 0)}–{f2(rg['80'][1], 0)}; 50% {f2(rg['50'][0], 0)}–{f2(rg['50'][1], 0)}")
                    if ch.get("spike"):
                        sp = {kk: v for kk, v in ch["spike"].items() if not isinstance(v, (list, dict))}
                        L.append(f"{k} spike warning (info only): {json.dumps(sp, default=str)[:300]}")
                    if ch.get("pcr") is not None:
                        L.append(f"{k} option chain: expiry {ch.get('expiry')}, PCR {f2(ch.get('pcr'))}, max pain {ch.get('max_pain')}, lot {ch.get('lot_size')}")
                except Exception as exc:  # noqa: BLE001
                    log.warning("octo range %s: %s", k, exc)
        # how fresh the data is
        try:
            f0 = features()
            rad0 = read_state_json("radar.json") or {}
            L.append(f"Data: daily NSE prices up to {f0['trading_date'].max().date() if f0 is not None else '–'}; radar last scan "
                     f"{rad0.get('date')} {(rad0.get('times') or ['–'])[-1]} ({rad0.get('mode') or '–'}).")
        except Exception:  # noqa: BLE001
            pass
        # alerts feed (fills, square-offs, range breaks, filings) when asked
        if re.search(r"alert|news|khabar|warning|filing|notif|kya hua|what happened", msg, re.I):
            try:
                ev = papertrade_events(",".join(watch[:20]) or None).get("events", [])[:10]
                L.append("\nALERTS (latest first):" if ev else "\nALERTS: none today")
                L += [f"- {e.get('ts', '')[:16]} {e.get('text')}" for e in ev]
            except Exception as exc:  # noqa: BLE001
                log.warning("octo events: %s", exc)
        # your paper account
        pos_by_key: dict = {}
        held: set[str] = set()
        try:
            b = papertrade_book()
            rk = b.get("risk") or {}
            L.append(f"\nYOUR PAPER ACCOUNT: value ₹{f2(b['equity'], 0)}, total P&L ₹{f2(b['total_pnl'], 0)}, today ₹{f2(rk.get('day_pnl'), 0)}, "
                     f"free money ₹{f2(b.get('available'), 0)}, trades today {rk.get('trades_today', 0)}, limits {rk.get('limits') or 'none'}.")
            for p in b.get("positions", []):
                pos_by_key[p["key"]] = p
                held.add((p["symbol"] if p["kind"] == "equity" else (p.get("underlying") or p["symbol"])).upper())
                L.append(f"- position key={p['key']}: {p.get('label') or p['symbol']} ({p['kind']}, {p['product']}) qty {p['qty']} avg ₹{f2(p['avg'])} "
                         f"now ₹{f2(p.get('ltp'))} P&L ₹{f2(p.get('pnl'), 0)} ({pc(p.get('pnl_pct'))})")
            for o in b.get("pending", [])[:10]:
                L.append(f"- waiting order: {o['side']} {o['qty']} {o.get('label') or o['symbol']} {o.get('order_type')} {o.get('tag')} "
                         f"price {o.get('price') or o.get('trigger')}")
            if not b.get("positions"):
                L.append("- no open positions")
            for c_ in b.get("closed", [])[:5]:
                L.append(f"- closed: {c_.get('label') or c_['symbol']} P&L after charges ₹{f2(c_.get('pnl'), 0)}")
        except Exception as exc:  # noqa: BLE001
            log.warning("octo account: %s", exc)
        # the AI's paper bots
        try:
            rep = memo(("octo_ai",), lambda: ptr.report(root, state), ttl=60, deps=_mtimes(ptr.book_path(root)))
            names = {"exam_rule": "Exam rule (practice only)", "top8": "Top 8 (practice only)", "option": "Best option (practice only)",
                     "overnight": "Overnight 5 (tested)", "strangle": "Weekly strangle (tested)", "intraday_sell": "Intraday strangle (tested)"}
            L.append("\nAI PAPER BOTS (since 26 Oct 2026, after charges):")
            for k, nm in names.items():
                s_ = (rep.get("by_rule") or {}).get(k) or {}
                if s_.get("trades"):
                    L.append(f"- {nm}: {s_['trades']} trades, win {s_['win_rate'] * 100:.0f}%, total ₹{f2(s_.get('rs_total'), 0)}")
                else:
                    L.append(f"- {nm}: no settled trades yet")
            op = [t for t in rep.get("trades", []) if t.get("status") == "open"]
            try:
                pa = portfolio_ai()
            except Exception as exc:  # noqa: BLE001 - the chat still works without live AI prices
                log.warning("octo ai pnl: %s", exc)
                pa = None
            if pa:
                L.append(f"- AI P&L for {pa['day']} (same as Portfolio): booked today ₹{f2(pa['today']['booked_full'], 0)} (full result of trades closed today, "
                         f"same as the calendar tile); open positions ₹{f2(pa['since_start']['open'], 0)} since entry; since start ₹{f2(pa['since_start']['total'], 0)}; "
                         f"{pa['stuck']} trade(s) waiting to settle (not in totals). Open AI P&L is before charges.")
            P = (pa or {}).get("positions", {})
            for t in op[:20]:
                x = P.get(t["id"]) or {}
                L.append(f"- AI open: {names.get(t['rule'], t['rule'])} {t.get('option') or t['symbol']} {t.get('side')} entry {t.get('price_at_signal')} ({t.get('date')})"
                         + (f", now {x.get('ltp')}, total ₹{f2(x.get('total'), 0)}, today ₹{f2(x.get('today'), 0)}" if x.get("ltp") is not None else "")
                         + (" [waiting to settle]" if x.get("stuck") else ""))
            for t in [t for t in rep.get("today", []) if t.get("status") == "closed"][:10]:
                L.append(f"- AI closed on {t.get('date')}: {names.get(t['rule'], t['rule'])} {t.get('option') or t['symbol']} ₹{f2(t.get('rs'), 0)} ({t.get('exit_reason')})")
        except Exception as exc:  # noqa: BLE001
            log.warning("octo ai: %s", exc)
        L.append("Bot rules: Overnight 5 buys 5 F&O stocks at 15:21, sells 9:20 next day. Weekly strangle sells a NIFTY call+put ~1.5x the expected move "
                 "away, 2 sessions before expiry, held to expiry (exam: +₹1,491/lot/week, 90% weeks up, worst week −₹18,300). Intraday strangle sells "
                 "NIFTY+BANKNIFTY call+put at 10:15, stop if +40%, else buy back 15:15.")
        # stocks mentioned / held / watched
        syms = _octo_symbols(msg, held, [w for w in watch if _SYMBOL.match(w.upper())])
        if syms:
            rad = read_state_json("radar.json") or {}
            cards = {c_["symbol"]: c_ for c_ in (rad["by_time"][rad["times"][-1]] if rad.get("times") else [])}
            live_q = {}
            if n is not None:
                try:
                    live_q = memo(("octo_q", tuple(syms)), lambda: n.stock_quotes(syms), ttl=10)
                except Exception:  # noqa: BLE001
                    live_q = {}
            f = features()
            L.append("\nSTOCKS:")
            for s_ in syms:
                g = f[f["symbol"] == s_] if f is not None else None
                if g is None or g.empty:
                    g = any_stock_features(s_)
                r = g.iloc[-1] if g is not None and len(g) else None
                q = live_q.get(s_) or {}
                line = f"- {s_}: now ₹{f2(q.get('ltp') or (r['close'] if r is not None else None))} ({pc(q.get('change_pct') if q else (r['ret_1d'] if r is not None else None))})"
                if r is not None:
                    line += (f", usual daily swing {pc(r.get('atr_pct')).lstrip('+')}, 52w ₹{f2(r.get('low_252'))}–₹{f2(r.get('high_252'))}, "
                             f"RSI {f2(r.get('rsi_14'), 0)}, last close date {r['trading_date'].date()}")
                c_ = cards.get(s_)
                if c_:
                    rg = c_.get("range") or {}
                    if (rg.get("close") or {}).get("80"):
                        line += f", likely to 15:15 (80%, tested) ₹{f2(rg['close']['80'][0])}–₹{f2(rg['close']['80'][1])}"
                    if (rg.get("hour") or {}).get("80"):
                        line += f", next hour (80%) ₹{f2(rg['hour']['80'][0])}–₹{f2(rg['hour']['80'][1])}"
                    if c_.get("warn"):
                        line += f", warnings: {', '.join(c_['warn'][:3])}"
                    if c_.get("reasons"):
                        line += f", today: {'; '.join(c_['reasons'][:3])}"
                L.append(line)
        # IPOs only when asked
        if re.search(r"\bipo|gmp|listing|allot", msg, re.I):
            try:
                d = json.loads(ipo_list().body)
                L.append("\nIPOS (GMP is unofficial):")
                for it in [i for i in d.get("items", []) if i.get("status") != "listed"][:14]:
                    pr = it.get("profit") or {}
                    L.append(f"- {it.get('name')} ({it.get('board') or ''}, {it['status']}): price {it.get('price_band') or it.get('price_hi')}, GMP {it.get('gmp')}"
                             + (f", expected listing profit 1 lot ₹{f2(pr.get('per_lot'), 0)} ({pr.get('lot')} shares, invest ₹{f2(pr.get('invest'), 0)})" if pr.get("per_lot") is not None
                                else (f", per share ₹{f2(pr.get('per_share'), 0)}" if pr else "")))
                rc = d.get("recent") or {}
                if rc.get("n"):
                    L.append(f"- last {rc['n']} NSE listings: {rc['above_issue']} opened above issue, {rc['below_issue']} below, median open {pc(rc['median_open'])}")
            except Exception as exc:  # noqa: BLE001
                log.warning("octo ipo: %s", exc)
        return "\n".join(L), pos_by_key

    def _octo_proposal(a: dict | None, pos_by_key: dict) -> dict | None:
        """Turn Octo's ACTION into a paper order the user can confirm (validated again by the normal order endpoint)."""
        if not a:
            return None
        if a.get("exit"):
            p = pos_by_key.get(str(a["exit"]))
            if not p:
                return None
            held = abs(int(p["qty"]))
            q = int(a.get("qty") or held)
            lot = int(p.get("lot") or 1)
            if q <= 0 or q > held or (p["kind"] != "equity" and q % lot):
                q = held
            o = {"kind": p["kind"], "side": "SELL" if p["qty"] > 0 else "BUY", "symbol": p["symbol"], "qty": q, "product": p["product"],
                 "neo": p.get("neo"), "label": p.get("label"), "lot": lot, "expiry": p.get("expiry"), "underlying": p.get("underlying"), "strike": p.get("strike")}
        else:
            sym = str(a.get("symbol") or "").upper()
            try:
                q = int(a.get("qty") or 0)
            except (TypeError, ValueError):
                return None
            if a.get("kind", "equity") != "equity" or not _SYMBOL.match(sym) or not 0 < q <= 1_000_000 or str(a.get("side")).upper() not in ("BUY", "SELL"):
                return None
            o = {"kind": "equity", "side": str(a["side"]).upper(), "symbol": sym, "qty": q, "product": a.get("product") if a.get("product") in ("CNC", "MIS") else "CNC"}
        o = {k: v for k, v in o.items() if v is not None}
        o["text"] = f"{o['side']} {o['qty']} {o.get('label') or o['symbol']} · {o['product']} · market price · paper"
        return o

    @app.get("/api/octo/status")
    def octo_status():
        from backend import octo

        on = octo.configured()
        return {"configured": any(on.values()), "keys": on, "providers": [p[0] for p in octo.providers() if on.get(p[1])], "usage": octo.usage(state)}

    @app.post("/api/octo/hear")
    async def octo_hear(request: Request):
        """Voice question -> text (raw audio body, max 3 MB, about a minute). The app then asks Octo with that text."""
        require_write(request)
        from starlette.concurrency import run_in_threadpool

        from backend import octo

        mime = request.headers.get("content-type", "")
        audio = await request.body()
        if not audio or len(audio) > 3_000_000:
            raise HTTPException(413 if audio else 400, "recording is empty or too long (max about a minute)")
        try:
            return await run_in_threadpool(octo.hear, state, audio, mime)
        except ValueError as exc:
            raise HTTPException(415, str(exc)) from None
        except octo.OctoUnavailable as exc:
            raise HTTPException(503, str(exc)) from None

    @app.post("/api/octo/chat")
    def octo_chat(body: OctoIn, request: Request):
        """One Octo AI answer, built from the app's own data. Never places an order (it can only propose one)."""
        require_write(request)
        from backend import octo

        data, pos_by_key = _octo_data(body.message, [w.upper() for w in body.watch][:20])
        try:
            r = octo.ask(state, data, [t.model_dump() for t in body.history], body.message)
        except octo.OctoUnavailable as exc:
            raise HTTPException(503, str(exc)) from None
        return _json_safe({"reply": r["reply"], "proposal": _octo_proposal(r["action"], pos_by_key), "provider": r["provider"],
                           "usage": octo.usage(state)})

    @app.get("/api/intraday")
    def intraday_report():
        rep = memo("intraday", lambda: read_state_json("intraday.json"), deps=_mtimes(state / "intraday.json"))
        if rep is None:
            raise HTTPException(404, "no intraday results yet - run `marketmind intraday --download`")
        return rep

    @app.get("/api/stocks/{symbol}/events")
    def stock_events(symbol: str):
        """Splits / bonuses / other price adjustments for one stock (from corporate_actions.csv)."""
        symbol = symbol.upper()
        if not _SYMBOL.match(symbol):
            raise HTTPException(400, "invalid symbol")
        from backend.core.config import load_config

        cfg = load_config(root / config_path) if config_path and (root / config_path).exists() else None
        path = root / cfg.data.corporate_actions if cfg and cfg.data.corporate_actions else None
        if path is None or not path.exists():
            return {"symbol": symbol, "events": []}
        mtime = path.stat().st_mtime
        if cache.get("ca_mtime") != mtime:
            cache["ca"] = pd.read_csv(path, dtype={"symbol": str})
            cache["ca_mtime"] = mtime
        rows = cache["ca"][cache["ca"]["symbol"] == symbol].sort_values("ex_date", ascending=False)
        return _json_safe({"symbol": symbol, "events": [describe_action(r) for r in rows.to_dict("records")]})

    # ------------------------------------------------ research artefacts
    @app.get("/api/knowledge")
    def knowledge():
        return _json_safe(read_state_json("knowledge.json", {"results": []}))

    @app.get("/api/intelligence")
    def intelligence():
        return _json_safe(read_state_json("model/report.json", {}))

    @app.get("/api/scan")
    def scan():
        return _json_safe(read_state_json("scan.json", {}))

    @app.get("/api/predictions")
    def predictions(mode: str | None = None, kind: str | None = None, limit: int = 300):
        if mode not in (None, "live", "replay") or kind not in (None, "signal", "watch"):
            raise HTTPException(400, "invalid filter")
        if not (state / "ledger.db").exists():
            return []
        return memo(("pred", mode, kind, limit),
                    lambda: _json_safe(ledger().predictions(mode=mode, kind=kind, limit=max(1, min(limit, 5000)))),
                    deps=_mtimes(state / "ledger.db"))

    @app.get("/api/paper")
    def paper():
        return memo_resp("paper", lambda: json_bytes(_paper()), ttl=300, deps=_mtimes(state / "paper.json", state / "ledger.db"))

    def _paper():
        from backend.intelligence.workflow import app_vs_me

        out = read_state_json("paper.json", {}) or {}
        if (state / "ledger.db").exists():
            out["app_vs_me"] = app_vs_me(ledger())
        return _json_safe(out)

    # ------------------------------------------------------ journal (write)
    @app.get("/api/journal")
    def journal():
        if not (state / "ledger.db").exists():
            return []
        return _json_safe(ledger().journal())

    @app.post("/api/journal")
    def add_journal(entry: JournalIn, request: Request):
        require_write(request)
        try:
            return ledger().add_journal(entry.model_dump())
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from None

    @app.delete("/api/journal/{jid}")
    def delete_journal(jid: int, request: Request):
        require_write(request)
        if not ledger().delete_journal(jid):
            raise HTTPException(404, "not found")
        return {"deleted": jid}

    @app.post("/api/decisions")
    def add_decision(d: DecisionIn, request: Request):
        require_write(request)
        try:
            return ledger().add_decision(d.prediction_id, d.action, d.reason or "")
        except KeyError:
            raise HTTPException(404, "prediction not found") from None

    # --------------------------------------------------------------- runs
    @app.get("/api/runs")
    def list_runs():
        items = []
        if runs.exists():
            for folder in sorted(runs.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                rj = folder / "run.json"
                if not rj.exists():
                    continue
                s = json.loads(rj.read_text(encoding="utf-8"))
                oos = s.get("segments", {}).get("out_of_sample", {})
                items.append(_json_safe({
                    "id": folder.name, "name": s.get("run_name"), "generated_at": s.get("generated_at"),
                    "strategy": s.get("strategy", {}).get("name"), "oos_cagr": oos.get("equity", {}).get("cagr"),
                    "oos_trades": oos.get("trades", {}).get("trades"),
                    "oos_expectancy": oos.get("trades", {}).get("expectancy_pct"),
                }))
        return items

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        folder = run_folder(run_id)
        summary = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        return _json_safe({
            "id": run_id, "summary": summary, "equity": _csv_records(folder / "equity.csv"),
            "trades": _csv_records(folder / "trades.csv"), "fills": _csv_records(folder / "fills.csv", limit=500),
            "events": _csv_records(folder / "events.csv"),
            "validation_issues": _csv_records(folder / "validation_issues.csv"),
        })

    @app.get("/api/runs/{run_id}/equity.png")
    def run_chart(run_id: str):
        png = run_folder(run_id) / "equity.png"
        if not png.exists():
            raise HTTPException(404, "no chart")
        return FileResponse(png, media_type="image/png")

    # ----------------------------------------------------------- companies + logos
    logo_dir = root / "data" / "logos"
    LOGO_TYPES = {".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg",
                  ".gif": "image/gif", ".ico": "image/x-icon"}

    def logo_file(sym: str) -> Path | None:
        for ext in LOGO_TYPES:
            p = logo_dir / f"{sym}{ext}"
            if p.exists():
                return p
        return None

    @app.get("/api/companies")
    def companies():
        return memo_resp("companies", lambda: json_bytes(_companies()), ttl=600,
                    deps=_mtimes(root / "data/nse/companies.csv", root / "data/nse/equity_list.csv", logo_dir))

    def _companies():
        p = root / "data" / "nse" / "companies.csv"
        out: dict[str, dict] = {}
        eq = root / "data" / "nse" / "equity_list.csv"
        if eq.exists():
            e = pd.read_csv(eq, dtype=str).fillna("")
            e.columns = [c.strip() for c in e.columns]
            for s, nm in zip(e["SYMBOL"].str.strip(), e["NAME OF COMPANY"].str.strip()):
                out[s] = {"name": nm, "industry": "", "all": True}
        if p.exists():
            df = pd.read_csv(p, dtype=str).fillna("")
            for r in df.itertuples(index=False):
                out[r.Symbol.strip()] = {"name": r._0.strip(), "industry": r.Industry.strip(), "n200": True}
        if logo_dir.exists():
            for f in logo_dir.iterdir():
                if f.suffix.lower() in LOGO_TYPES and _SYMBOL.match(f.stem.upper()):
                    out.setdefault(f.stem.upper(), {})["logo"] = True
        return out

    @app.get("/api/logo/{symbol}")
    def logo(symbol: str):
        sym = symbol.upper()
        if not _SYMBOL.match(sym):
            raise HTTPException(400, "invalid symbol")
        p = logo_file(sym)
        if p is None:
            raise HTTPException(404, "no logo")
        return FileResponse(p, media_type=LOGO_TYPES[p.suffix.lower()], headers={"Cache-Control": "max-age=86400",
                                                                                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    # ----------------------------------------------------------- live (Kotak Neo, read-only)
    @app.get("/api/live/status")
    def live_status():
        try:
            n = neo_client()
        except HTTPException as exc:
            return {"enabled": False, "provider": "kotak_neo", "message": exc.detail}
        return {"enabled": True, "provider": "kotak_neo", "market_open": n.is_open(), "orders": "disabled (data only)"}

    @app.get("/api/live/indices")
    def live_indices():
        n = neo_client()
        return neo_call(lambda: {"market_open": n.is_open(), "indices": n.indices()})

    @app.get("/api/live/index/{key}")
    def live_index(key: str, range: str = "1D", interval: str | None = None):  # noqa: A002 - query name
        n = neo_client()
        if not re.match(r"^[A-Z0-9]{2,15}$", key.upper()):
            raise HTTPException(400, "invalid index")
        return swr(("idx", key.upper(), range, interval),
                   lambda: neo_call(lambda: both(lambda: n.index_quote(key), lambda: n.index_candles(key, range, interval), n)),
                   fresh=live_ttl(n, 20), stale=900)

    @app.get("/api/live/expiries/{key}")
    def live_expiries(key: str):
        n = neo_client()
        return memo(("exp", key.upper()), lambda: neo_call(lambda: {"expiries": n.expiries(key)}), ttl=600)

    @app.get("/api/live/chain/{key}")
    def live_chain(key: str, expiry: str | None = None, strikes: int = 20):
        n = neo_client()
        if expiry and not re.match(r"^\d{4}-\d{2}-\d{2}$", expiry):
            raise HTTPException(400, "expiry must be YYYY-MM-DD")
        c = memo(("chain", key.upper(), expiry, strikes), lambda: neo_call(lambda: n.option_chain(key, expiry, strikes)),
                 ttl=live_ttl(n, 3, 300))
        if not c.get("strikes"):  # Kotak sends nothing outside market hours -> last NSE end-of-day chain
            from backend.data.providers.nse_fo import eod_chain

            e = memo(("eod", key.upper(), expiry), lambda: _eod_with_tokens(key.upper(), expiry, n), ttl=900)
            if e:
                return _json_safe(e)
        return c

    def _eod_with_tokens(key, expiry, n):
        from backend.data.providers.nse_fo import eod_chain

        c = eod_chain(key, root / "data/nse_fo/raw", expiry)
        return n.attach_fo_tokens(c) if c and n is not None else c

    @app.get("/api/live/stock/{symbol}")
    def live_stock(symbol: str, range: str = "1D", interval: str | None = None):  # noqa: A002
        n = neo_client()
        sym = symbol.upper()
        if not _SYMBOL.match(sym):
            raise HTTPException(400, "invalid symbol")
        return swr(("stk", sym, range, interval),
                   lambda: neo_call(lambda: both(lambda: n.stock_quotes([sym]).get(sym), lambda: n.stock_candles(sym, range, interval), n)),
                   fresh=live_ttl(n, 20), stale=900)

    @app.get("/api/live/contract")
    def live_contract(neo: str, range: str = "1D", interval: str | None = None):  # noqa: A002
        n = neo_client()
        return swr(("ctr", neo, range, interval), lambda: neo_call(lambda: {**n.contract(neo, range, interval), "market_open": n.is_open()}),
                   fresh=live_ttl(n, 5), stale=900)

    @app.get("/api/live/tick")
    def live_tick(kind: str, key: str):
        """Latest quote only, for moving the last candle every ~2 s while the market is open."""
        n = neo_client()
        if kind == "index":
            if not re.match(r"^[A-Z0-9]{2,15}$", key.upper()):
                raise HTTPException(400, "invalid index")
            fn = lambda: n.index_quote(key)  # noqa: E731
        elif kind == "stock":
            sym = key.upper()
            if not _SYMBOL.match(sym):
                raise HTTPException(400, "invalid symbol")
            fn = lambda: n.stock_quotes([sym]).get(sym)  # noqa: E731
        elif kind == "contract":
            fn = lambda: n.contract_quote(key)  # noqa: E731
        else:
            raise HTTPException(400, "kind must be index, stock or contract")
        return neo_call(lambda: {"quote": fn(), "market_open": n.is_open(), "server_time": n.clock().isoformat()})

    @app.get("/api/live/movers")
    def live_movers():
        """Live quotes for the whole research universe (4 Kotak calls of 50), for movers during market hours."""
        n = neo_client()
        f = features()
        syms = sorted(f["symbol"].unique().tolist()) if f is not None else []
        if not n.is_open():
            return {"market_open": False, "quotes": {}}
        return neo_call(lambda: {"market_open": True, "quotes": n.stock_quotes(syms)})

    @app.get("/api/live/quotes")
    def live_quotes(symbols: str):
        n = neo_client()
        syms = [s for s in symbols.upper().split(",") if _SYMBOL.match(s)][:100]
        return neo_call(lambda: {"quotes": n.stock_quotes(syms), "market_open": n.is_open()})

    # ----------------------------------------------------------- PIN login (only when LT_PIN_HASH is set)
    @app.get("/login")
    def login_page():
        from backend.api import auth

        return HTMLResponse(auth.LOGIN_HTML, headers={"Cache-Control": "no-store"})

    @app.get("/login.js")
    def login_js():
        from backend.api import auth

        return Response(auth.LOGIN_JS, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.post("/api/login")
    def login(body: LoginIn, request: Request):
        from backend.api import auth

        require_write(request)
        if not auth.enabled():
            return {"ok": True}
        ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "?")).split(",")[0].strip()
        wait = auth.locked(ip)
        if wait:
            raise HTTPException(429, f"Too many wrong PINs. Try again in {max(1, wait // 60)} min.")
        if not auth.check_pin(body.pin, os.environ["LT_PIN_HASH"]):
            auth.record_fail(ip)
            time.sleep(0.5)
            raise HTTPException(401, "Wrong PIN")
        auth.clear(ip)
        resp = Response('{"ok":true}', media_type="application/json")
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        resp.set_cookie(auth.COOKIE, auth.make_token(), max_age=auth.SESSION_DAYS * 86400, httponly=True, secure=secure, samesite="strict", path="/")
        return resp

    @app.post("/api/logout")
    def logout(request: Request):
        from backend.api import auth

        require_write(request)
        resp = Response('{"ok":true}', media_type="application/json")
        resp.delete_cookie(auth.COOKIE, path="/")
        return resp

    @app.get("/")
    def index():
        # cache-busting: the script/style URLs change whenever the files change, so browsers never run stale code
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        for name in ("app.js", "style.css", "ui.css", "theme.js", "screens.js", "simple.js", "octo.js"):
            if not (STATIC / name).exists():
                continue
            v = int((STATIC / name).stat().st_mtime)
            html = html.replace(f'/static/{name}"', f'/static/{name}?v={v}"')
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        from backend.api import auth

        path = request.url.path
        if auth.enabled() and path not in auth.PUBLIC and path != "/login.js" and not auth.valid_token(request.cookies.get(auth.COOKIE)):
            if path.startswith("/api/"):
                return Response('{"detail":"login required"}', status_code=401, media_type="application/json")
            from fastapi.responses import RedirectResponse

            return RedirectResponse("/login", status_code=303)
        from backend.live.kotak_neo import URGENT

        tok = URGENT.set(path.startswith("/api/"))  # a person is waiting: their Kotak calls go first
        try:
            resp = await call_next(request)
        finally:
            URGENT.reset(tok)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/static/") and request.url.path.endswith((".js", ".css", ".html")):
            resp.headers["Cache-Control"] = "no-cache"  # always revalidate, so updates show after a normal reload
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "connect-src 'self'; frame-ancestors 'none'")
        return resp

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.add_middleware(GZipMiddleware, minimum_size=2048)

    def warm() -> None:
        """Fill the server cache for the heaviest pages so the first click is instant (called by `marketmind dashboard`)."""
        for fn in (home, stocks, companies, fo_radar, intraday_report, paper, lambda: options_chain("NIFTY"), lambda: options_chain("BANKNIFTY")):
            try:
                fn()
            except Exception:  # noqa: BLE001 - missing data for a page is fine
                pass

    app.state.warm = warm
    return app
