"""Manual paper trading: your own Buy/Sell clicks, filled at the live price, with Indian charges.

Nothing here talks to a broker's order API. Orders are rows in a local JSON file
(data/live/paper/manual.json). Prices come from the read-only quote feed (or the last
close when the market is shut, flagged `after_hours`).

Positions use average cost: adding to a position moves the average; reducing it books
P&L against the average. Intraday (MIS) positions are squared off at 15:20.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

START_CAPITAL = 1_000_000.0
KINDS = ("equity", "future", "option")
PRODUCTS = ("CNC", "MIS", "NRML")
_LOCK = threading.Lock()


def book_path(root: str | Path) -> Path:
    return Path(root) / "data/live/paper/manual.json"


def load(root) -> dict:
    p = book_path(root)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {"capital": START_CAPITAL, "orders": [], "created": datetime.now().isoformat(timespec="seconds")}


def save(root, book: dict) -> None:
    p = book_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(book, indent=1), encoding="utf-8")
    tmp.replace(p)


# ------------------------------------------------------------------ charges (discount broker, NSE rates)
def charges(kind: str, product: str, side: str, qty: float, price: float) -> dict:
    """Charges for one order, in rupees. Approximate current NSE / discount-broker rates."""
    v = abs(qty) * price
    buy = side == "BUY"
    if kind == "equity" and product == "CNC":  # delivery
        brk = min(20.0, 0.001 * v)
        stt = 0.001 * v
        exch = 0.0000297 * v
        stamp = 0.00015 * v if buy else 0.0
        dp = 0.0 if buy else 15.93
    elif kind == "equity":  # intraday
        brk = min(20.0, 0.0003 * v)
        stt = 0.0 if buy else 0.00025 * v
        exch = 0.0000297 * v
        stamp = 0.00003 * v if buy else 0.0
        dp = 0.0
    elif kind == "future":
        brk = min(20.0, 0.0003 * v)
        stt = 0.0 if buy else 0.0002 * v
        exch = 0.0000173 * v
        stamp = 0.00002 * v if buy else 0.0
        dp = 0.0
    else:  # option (premium value)
        brk = 20.0 if v > 0 else 0.0
        stt = 0.0 if buy else 0.001 * v
        exch = 0.0003503 * v
        stamp = 0.00003 * v if buy else 0.0
        dp = 0.0
    sebi = 0.000001 * v
    gst = 0.18 * (brk + exch + sebi)
    parts = {"brokerage": brk, "stt": stt, "exchange": exch + sebi, "stamp": stamp, "gst": gst, "dp": dp}
    parts = {k: round(x, 2) for k, x in parts.items()}
    parts["total"] = round(sum(parts.values()), 2)
    return parts


# ------------------------------------------------------------------ positions
def inst_key(o: dict) -> str:
    return f"{o['kind']}|{o.get('neo') or o['symbol']}|{o['product']}"


def positions(orders: list[dict]) -> tuple[dict[str, dict], float]:
    """Net positions (average cost) and total realised P&L before charges."""
    pos: dict[str, dict] = {}
    realised_total = 0.0
    for o in orders:
        k = inst_key(o)
        p = pos.setdefault(k, {"key": k, "kind": o["kind"], "symbol": o["symbol"], "label": o.get("label") or o["symbol"],
                               "neo": o.get("neo"), "product": o["product"], "lot": o.get("lot") or 1, "expiry": o.get("expiry"),
                               "underlying": o.get("underlying"), "strike": o.get("strike"), "qty": 0, "avg": 0.0, "realised": 0.0, "charges": 0.0,
                               "opened": o["ts"], "last_price": o["price"]})
        q = o["qty"] if o["side"] == "BUY" else -o["qty"]
        p["charges"] += o["charges"]["total"]
        p["last_price"] = o["price"]
        if p["qty"] == 0 or (p["qty"] > 0) == (q > 0):  # open or add
            new = p["qty"] + q
            p["avg"] = (p["avg"] * abs(p["qty"]) + o["price"] * abs(q)) / abs(new)
            if p["qty"] == 0:
                p["opened"] = o["ts"]
            p["qty"] = new
        else:  # reduce / close / flip
            closed = min(abs(q), abs(p["qty"]))
            pnl = (o["price"] - p["avg"]) * closed * (1 if p["qty"] > 0 else -1)
            p["realised"] += pnl
            realised_total += pnl
            rest = abs(q) - closed
            p["qty"] += q if rest == 0 else (-p["qty"])
            if rest:
                p["qty"], p["avg"], p["opened"] = (rest if q > 0 else -rest), o["price"], o["ts"]
            elif p["qty"] == 0:
                p["avg"] = 0.0
    return pos, realised_total


def _cash(capital: float, orders: list[dict]) -> float:
    cash = capital
    for o in orders:
        v = o["qty"] * o["price"]
        cash += (-v if o["side"] == "BUY" else v) - o["charges"]["total"]
    return cash


def day_pnl(book: dict, prices: dict[str, float | None], prevs: dict[str, float | None], day: str) -> dict:
    """Today's P&L like a broker, per instrument and in total: value now - value at the previous close - money spent
    on it today (+ money received) - today's charges. So a position opened today counts from its fill price, one
    carried from earlier days from yesterday's close, and a trade closed today counts in full after charges.
    {"total": float | None, "by_key": {inst_key: float | None}}; None = a carried position has no previous close."""
    held0, _ = positions([o for o in book["orders"] if o["ts"][:10] < day])
    now_pos, _ = positions(book["orders"])
    flow: dict[str, float] = {}
    for o in book["orders"]:
        if o["ts"][:10] >= day:
            k = inst_key(o)
            v = o["qty"] * o["price"]
            flow[k] = flow.get(k, 0.0) + (v if o["side"] == "SELL" else -v) - o["charges"]["total"]
    out: dict[str, float | None] = {}
    for k in set(flow) | {k for k, p in held0.items() if p["qty"]}:
        q0 = held0.get(k, {}).get("qty", 0)
        p = now_pos.get(k) or {}
        q1 = p.get("qty", 0)
        ltp = prices.get(k)
        if ltp is None:
            ltp = p.get("last_price")
        pc = prevs.get(k) if q0 else 0.0
        out[k] = None if (q0 and pc is None) or (q1 and ltp is None) else round(q1 * (ltp or 0) - q0 * pc + flow.get(k, 0.0), 2)
    tot = None if any(v is None for v in out.values()) else round(sum(out.values()), 2)
    return {"total": tot, "by_key": out}


def round_trips(orders: list[dict]) -> list[dict]:
    """Your closed trades, one per round trip (opened -> back to flat, or flipped), with the date it closed.
    pnl is after the charges of every order in the trip. Newest first."""
    cur: dict[str, dict] = {}
    out: list[dict] = []
    for o in orders:
        k = inst_key(o)
        q = o["qty"] if o["side"] == "BUY" else -o["qty"]
        t = cur.get(k)
        if t is None:
            t = cur[k] = {"key": k, "kind": o["kind"], "symbol": o["symbol"], "label": o.get("label") or o["symbol"], "product": o["product"],
                          "side": "long" if q > 0 else "short", "opened": o["ts"], "qty": 0, "avg": 0.0, "max_qty": 0, "gross": 0.0,
                          "charges": 0.0, "exit_val": 0.0, "exit_qty": 0}
        rest = 0
        if t["qty"] == 0 or (t["qty"] > 0) == (q > 0):  # open or add
            new = t["qty"] + q
            t["avg"] = (t["avg"] * abs(t["qty"]) + o["price"] * abs(q)) / abs(new)
            t["qty"] = new
            t["max_qty"] = max(t["max_qty"], abs(new))
            t["charges"] += o["charges"]["total"]
        else:  # reduce / close / flip
            closed = min(abs(q), abs(t["qty"]))
            share = closed / abs(q)
            t["gross"] += (o["price"] - t["avg"]) * closed * (1 if t["qty"] > 0 else -1)
            t["charges"] += o["charges"]["total"] * share
            t["exit_val"] += o["price"] * closed
            t["exit_qty"] += closed
            t["qty"] += q if abs(q) <= abs(t["qty"]) else -t["qty"]
            rest = abs(q) - closed
            if t["qty"] == 0:
                out.append({"key": k, "kind": t["kind"], "symbol": t["symbol"], "label": t["label"], "product": t["product"], "side": t["side"],
                            "opened": t["opened"], "closed": o["ts"], "qty": t["max_qty"], "entry": round(t["avg"], 2),
                            "exit": round(t["exit_val"] / t["exit_qty"], 2), "charges": round(t["charges"], 2),
                            "pnl": round(t["gross"] - t["charges"], 2)})
                del cur[k]
                if rest:  # flipped: the rest opens a new trip at this price
                    cur[k] = {"key": k, "kind": o["kind"], "symbol": o["symbol"], "label": o.get("label") or o["symbol"], "product": o["product"],
                              "side": "long" if q > 0 else "short", "opened": o["ts"], "qty": rest if q > 0 else -rest, "avg": o["price"],
                              "max_qty": rest, "gross": 0.0, "charges": o["charges"]["total"] * (1 - share), "exit_val": 0.0, "exit_qty": 0}
    return sorted(out, key=lambda r: r["closed"], reverse=True)


def summary(book: dict, prices: dict[str, float | None]) -> dict:
    """prices: inst_key -> current price (None = unknown, use the last trade price)."""
    pos, realised = positions(book["orders"])
    paid = sum(o["charges"]["total"] for o in book["orders"])
    cash = _cash(book["capital"], book["orders"])
    open_rows, closed_rows = [], []
    unreal = invested = current = 0.0
    for p in pos.values():
        if p["qty"] == 0:
            closed_rows.append(p | {"pnl": round(p["realised"] - p["charges"], 2)})
            continue
        ltp = prices.get(p["key"])
        stale = ltp is None
        ltp = p["last_price"] if stale else ltp
        u = (ltp - p["avg"]) * p["qty"]
        unreal += u
        invested += abs(p["qty"]) * p["avg"]
        current += abs(p["qty"]) * ltp
        open_rows.append(p | {"ltp": ltp, "stale": stale, "pnl": round(u, 2), "pnl_pct": (ltp / p["avg"] - 1) * (1 if p["qty"] > 0 else -1) if p["avg"] else None,
                              "value": round(p["qty"] * ltp, 2)})
    equity = cash + sum(r["qty"] * r["ltp"] for r in open_rows)
    return {"capital": book["capital"], "cash": round(cash, 2), "equity": round(equity, 2), "invested": round(invested, 2),
            "current": round(current, 2), "unrealised": round(unreal, 2), "realised": round(realised, 2), "charges": round(paid, 2),
            "total_pnl": round(equity - book["capital"], 2), "positions": sorted(open_rows, key=lambda r: r["opened"], reverse=True),
            "closed": sorted(closed_rows, key=lambda r: r["opened"], reverse=True)[:50],
            "trips": round_trips(book["orders"])[:300],
            "orders": list(reversed(book["orders"][-200:])), "created": book.get("created"),
            "pending": sorted(book.get("pending", []), key=lambda p: p["ts"], reverse=True),
            "history": list(reversed(book.get("history", [])[-100:])),
            "available": round(available(book), 2), "margin_used": round(margin_used(book), 2)}


# ------------------------------------------------------------------ orders
def validate(o: dict) -> dict:
    kind, side, product = o.get("kind"), str(o.get("side", "")).upper(), o.get("product") or ("CNC" if o.get("kind") == "equity" else "NRML")
    if kind not in KINDS:
        raise ValueError("kind must be equity, future or option")
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    if product not in PRODUCTS or (kind == "equity") == (product == "NRML"):
        raise ValueError("product must be CNC/MIS for stocks, NRML/MIS for F&O")
    qty = int(o.get("qty") or 0)
    lot = int(o.get("lot") or 1)
    if not 0 < qty <= 1_000_000:
        raise ValueError("quantity must be between 1 and 10,00,000")
    if kind != "equity" and qty % max(lot, 1):
        raise ValueError(f"F&O quantity must be a multiple of the lot size ({lot})")
    if kind != "equity" and not o.get("neo"):
        raise ValueError("F&O orders need the contract token")
    return {"kind": kind, "side": side, "product": product, "qty": qty, "lot": lot, "symbol": str(o["symbol"]).upper()[:40],
            "label": (o.get("label") or o["symbol"])[:60], "neo": o.get("neo"), "expiry": o.get("expiry"), "underlying": o.get("underlying")}


def place(root, order: dict, price: float, after_hours: bool, preview: bool = False) -> dict:
    o = validate(order)
    if not price or price <= 0:
        raise ValueError("no price available for this instrument")
    with _LOCK:
        book = load(root)
        if o["kind"] == "equity" and o["product"] == "CNC" and o["side"] == "SELL":
            held = positions(book["orders"])[0].get(inst_key(o), {}).get("qty", 0)
            if held < o["qty"]:
                raise ValueError(f"you hold {max(held, 0)} shares for delivery; short selling needs Intraday (MIS)")
        row = o | {"id": f"{int(time.time() * 1000):x}", "ts": datetime.now().isoformat(timespec="seconds"), "price": round(float(price), 2),
                   "after_hours": bool(after_hours), "charges": charges(o["kind"], o["product"], o["side"], o["qty"], float(price))}
        if preview:
            return row
        book["orders"].append(row)
        save(root, book)
        return row


def reset(root, capital: float = START_CAPITAL) -> dict:
    if not 10_000 <= capital <= 1e9:
        raise ValueError("capital must be between ₹10,000 and ₹100 crore")
    with _LOCK:
        book = {"capital": float(capital), "orders": [], "pending": [], "history": [], "created": datetime.now().isoformat(timespec="seconds")}
        save(root, book)
    return book


# ------------------------------------------------------------------ Groww-style order types
# MARKET  fills now at the live price (last price when the market is shut)
# LIMIT   BUY fills when price <= limit, SELL when price >= limit (at the live price, never worse than the limit)
# SL      stop-limit: BUY wakes up when price >= trigger, SELL when price <= trigger, then works as a LIMIT order
# SL-M    stop-market: same trigger, then fills at the live price
# Any MARKET/LIMIT order can carry a stop loss and/or target: when it fills, two exit orders are placed;
# when one of them fills the other is cancelled (one-cancels-other).
ORDER_TYPES = ("MARKET", "LIMIT", "SL", "SL-M")
TICK = 0.05
INTRADAY_MARGIN = 0.20   # ~5x leverage on intraday stocks (varies by stock and broker)
FUTURES_MARGIN = 0.15    # ~SPAN + exposure for index/stock futures (approximate)


def _tick(x):
    return round(round(float(x) / TICK) * TICK, 2) if x else None


def _new_id(book) -> str:
    return f"{int(time.time() * 1000):x}{len(book.get('orders', [])) + len(book.get('pending', [])) + len(book.get('history', []))}"


def margin_for(kind: str, product: str, side: str, qty: float, price: float, strike: float | None = None) -> float:
    """Approximate money blocked to hold this position (paper money, labelled 'approx.' in the app)."""
    v = abs(qty) * price
    if kind == "equity":
        if product == "CNC":
            return v if side == "BUY" else 0.0          # delivery sell = selling shares you already hold
        return INTRADAY_MARGIN * v
    if kind == "future":
        return FUTURES_MARGIN * v
    if side == "BUY":                                   # option buyer pays the premium
        return v
    return FUTURES_MARGIN * abs(qty) * (strike or price) + v  # option seller: approx. like a future + premium


def margin_used(book: dict) -> float:
    used = 0.0
    for p in positions(book["orders"])[0].values():
        if p["qty"]:
            used += margin_for(p["kind"], p["product"], "BUY" if p["qty"] > 0 else "SELL", p["qty"], p["avg"], p.get("strike"))
    for o in book.get("pending", []):
        if o.get("tag", "entry") == "entry":
            used += margin_for(o["kind"], o["product"], o["side"], o["qty"], o.get("price") or o.get("trigger") or 0, o.get("strike"))
    return used


def available(book: dict) -> float:
    """Free paper money: start capital + booked P&L - charges - money blocked by positions and open orders."""
    _, realised = positions(book["orders"])
    paid = sum(o["charges"]["total"] for o in book["orders"])
    return book["capital"] + realised - paid - margin_used(book)


def _adds_exposure(book: dict, o: dict) -> float:
    """Quantity of this order that opens or increases a position (the part that needs margin)."""
    held = positions(book["orders"])[0].get(inst_key(o), {}).get("qty", 0)
    q = o["qty"] if o["side"] == "BUY" else -o["qty"]
    if held == 0 or (held > 0) == (q > 0):
        return abs(q)
    return max(0, abs(q) - abs(held))


def validate_order_type(o: dict, ltp: float | None) -> dict:
    t = (o.get("order_type") or "MARKET").upper()
    if t not in ORDER_TYPES:
        raise ValueError("order type must be Market, Limit, SL or SL-M")
    price, trig = _tick(o.get("price")), _tick(o.get("trigger"))
    buy = o["side"] == "BUY"
    if t in ("LIMIT", "SL") and not (price and price > 0):
        raise ValueError("enter a limit price")
    if t in ("SL", "SL-M"):
        if not (trig and trig > 0):
            raise ValueError("enter a trigger price")
        if ltp:
            if buy and trig <= ltp:
                raise ValueError(f"buy stop-loss trigger must be above the current price ({ltp:,.2f})")
            if not buy and trig >= ltp:
                raise ValueError(f"sell stop-loss trigger must be below the current price ({ltp:,.2f})")
        if t == "SL" and (price < trig if buy else price > trig):
            raise ValueError("for a buy SL the limit price must be at or above the trigger; for a sell SL at or below it")
    sl, tg = _tick(o.get("sl")), _tick(o.get("target"))
    if (sl or tg) and t not in ("MARKET", "LIMIT"):
        raise ValueError("stop loss / target can be added to Market or Limit orders")
    ref = price if t == "LIMIT" else ltp
    if ref:
        if sl and (sl >= ref if buy else sl <= ref):
            raise ValueError(f"stop loss must be {'below' if buy else 'above'} the entry price ({ref:,.2f})")
        if tg and (tg <= ref if buy else tg >= ref):
            raise ValueError(f"target must be {'above' if buy else 'below'} the entry price ({ref:,.2f})")
    return {"order_type": t, "price": price if t in ("LIMIT", "SL") else None, "trigger": trig if t in ("SL", "SL-M") else None,
            "sl": sl, "target": tg, "strike": float(o["strike"]) if o.get("strike") else None}


def _fill(book: dict, o: dict, px: float, now: datetime, after_hours: bool = False) -> dict:
    keep = ("kind", "side", "product", "qty", "lot", "symbol", "label", "neo", "expiry", "underlying", "strike", "order_type", "tag", "group")
    row = {k: o.get(k) for k in keep} | {"id": o.get("id") or _new_id(book), "ts": now.isoformat(timespec="seconds"), "price": round(float(px), 2),
                                         "after_hours": after_hours, "charges": charges(o["kind"], o["product"], o["side"], o["qty"], float(px))}
    if o.get("auto"):
        row["auto"] = o["auto"]
    book["orders"].append(row)
    # attached stop loss / target -> two exit orders, one cancels the other
    if o.get("sl") or o.get("target"):
        gid = row["id"]
        exit_side = "SELL" if o["side"] == "BUY" else "BUY"
        base = {k: o.get(k) for k in ("kind", "product", "qty", "lot", "symbol", "label", "neo", "expiry", "underlying", "strike")}
        validity = "DAY" if o["product"] == "MIS" else "GTC"
        if o.get("sl"):
            book["pending"].append(base | {"id": _new_id(book) + "s", "side": exit_side, "order_type": "SL-M", "trigger": o["sl"], "price": None,
                                           "tag": "sl", "group": gid, "validity": validity, "ts": row["ts"]})
        if o.get("target"):
            book["pending"].append(base | {"id": _new_id(book) + "t", "side": exit_side, "order_type": "LIMIT", "price": o["target"], "trigger": None,
                                           "tag": "target", "group": gid, "validity": validity, "ts": row["ts"]})
    if o.get("tag") in ("sl", "target"):
        _close_pending(book, lambda p: p.get("group") == o.get("group") and p["id"] != o["id"], "cancelled (other leg filled)", now)
    return row


def _close_pending(book: dict, match, status: str, now: datetime) -> int:
    keep, gone = [], []
    for p in book.get("pending", []):
        (gone if match(p) else keep).append(p)
    book["pending"] = keep
    book.setdefault("history", []).extend(p | {"status": status, "closed_at": now.isoformat(timespec="seconds")} for p in gone)
    book["history"] = book["history"][-300:]
    return len(gone)


def submit(root, order: dict, ltp: float | None, is_open: bool, now: datetime | None = None, preview: bool = False,
           day_pnl: float | None = None) -> dict:
    """Place a paper order of any type. Returns {'status': 'filled'|'pending', 'order': row, ...}."""
    now = now or datetime.now()
    o = validate(order)
    o |= validate_order_type(order, ltp)
    if o["order_type"] == "MARKET" and not ltp:
        raise ValueError("no price available for this instrument")
    with _LOCK:
        book = load(root)
        book.setdefault("pending", [])
        book.setdefault("history", [])
        modify = order.get("modify")
        if modify:
            old = next((p for p in book["pending"] if p["id"] == modify), None)
            if not old:
                raise ValueError("that order is no longer open (it may have filled)")
            book["pending"] = [p for p in book["pending"] if p["id"] != modify]  # free its margin for the check below
        if o["kind"] == "equity" and o["product"] == "CNC" and o["side"] == "SELL":
            held = positions(book["orders"])[0].get(inst_key(o), {}).get("qty", 0)
            if held < o["qty"]:
                raise ValueError(f"you hold {max(held, 0)} shares for delivery; short selling needs Intraday")
        ref = o["price"] or o["trigger"] or ltp
        need = margin_for(o["kind"], o["product"], o["side"], _adds_exposure(book, o), ref, o.get("strike"))
        cost = charges(o["kind"], o["product"], o["side"], o["qty"], ref)
        free = available(book)
        info = {"margin": round(need, 2), "available": round(free, 2), "charges": cost, "ref_price": ref,
                "risk": risk_check(book, o, ref, day_pnl or 0.0, now)}
        if need + cost["total"] > free + 0.01:
            if preview:
                return info | {"status": "insufficient", "order": o}
            raise ValueError(f"not enough paper money: needs ₹{need + cost['total']:,.0f}, available ₹{free:,.0f}")
        if preview:
            return info | {"status": "preview", "order": o}
        if info["risk"]["status"] == "BLOCK":
            raise ValueError("Blocked by your risk limits: " + "; ".join(x["msg"] for x in info["risk"]["checks"] if not x["ok"]))
        o |= {"id": _new_id(book), "ts": now.isoformat(timespec="seconds"), "tag": "entry"}
        if modify:
            book["history"].append(old | {"status": "modified", "closed_at": now.isoformat(timespec="seconds")})
        if o["order_type"] == "MARKET":
            row = _fill(book, o, ltp, now, after_hours=not is_open)
            save(root, book)
            return info | {"status": "filled", "order": row}
        o["validity"] = "DAY"
        book["pending"].append(o)
        if is_open and ltp:
            _match(book, {inst_key(o): ltp}, now)
        save(root, book)
        filled = next((r for r in reversed(book["orders"]) if r["id"] == o["id"]), None)
        return info | ({"status": "filled", "order": filled} if filled else {"status": "pending", "order": o})


# ------------------------------------------------------------------ risk manager (your own limits) + events
LIMIT_KEYS = ("max_loss_trade", "daily_loss", "max_trades")


def get_limits(book: dict) -> dict:
    return {k: (book.get("limits") or {}).get(k) for k in LIMIT_KEYS}


def set_limits(root, lim: dict) -> dict:
    clean = {}
    for k in LIMIT_KEYS:
        v = lim.get(k)
        if v in (None, "", 0):
            clean[k] = None
            continue
        v = float(v)
        if not (0 < v < 1e9):
            raise ValueError(f"{k.replace('_', ' ')} must be a positive number")
        clean[k] = int(v) if k == "max_trades" else round(v, 2)
    with _LOCK:
        book = load(root)
        book["limits"] = clean
        save(root, book)
    return clean


def ensure_day(root, equity: float, now: datetime) -> dict:
    """Remember the portfolio value at the first look of each day (so today's P&L = value now - that)."""
    today = now.date().isoformat()
    with _LOCK:
        book = load(root)
        d = book.get("day") or {}
        if d.get("date") != today:
            book["day"] = d = {"date": today, "start_equity": round(float(equity), 2)}
            save(root, book)
    return d


def trades_today(book: dict, now: datetime) -> int:
    today = now.date().isoformat()
    filled = sum(1 for o in book["orders"] if o.get("tag") == "entry" and o["ts"][:10] == today)
    waiting = sum(1 for p in book.get("pending", []) if p.get("tag") == "entry" and p["ts"][:10] == today)
    return filled + waiting


def risk_check(book: dict, o: dict, ref: float | None, day_pnl: float, now: datetime) -> dict:
    """Your limits on an order that opens or adds to a position (exits are always allowed). PASS or BLOCK + plan numbers."""
    lim = get_limits(book)
    opening = _adds_exposure(book, o)
    buy = o["side"] == "BUY"
    sl, tg = o.get("sl"), o.get("target")
    per = abs(ref - sl) if (sl and ref) else None
    loss = per * opening if per is not None else None
    gain = abs(tg - ref) * opening if (tg and ref) else None
    out = {"opening_qty": opening, "loss_at_stop": round(loss, 2) if loss is not None else None,
           "gain_at_target": round(gain, 2) if gain is not None else None,
           "rr": round(abs(tg - ref) / per, 2) if (tg and per) else None, "limits": lim,
           "day_pnl": round(day_pnl, 2), "trades_today": trades_today(book, now), "checks": []}
    ck = out["checks"]
    if opening <= 0:
        ck.append({"name": "exit", "ok": True, "msg": "exit / reduce orders are always allowed"})
    else:
        if lim["max_loss_trade"]:
            m = lim["max_loss_trade"]
            if per is None:
                ck.append({"name": "max_loss_trade", "ok": False, "msg": f"add a stop loss: your limit is ₹{m:,.0f} loss per trade"})
            elif loss > m + 0.5:
                lot = max(1, int(o.get("lot") or 1))
                fit = int(m // (per * lot)) * lot
                ck.append({"name": "max_loss_trade", "ok": False,
                           "msg": f"loss at stop ₹{loss:,.0f} is over your ₹{m:,.0f} limit" + (f" (max qty {fit:g})" if fit else " (stop too far for even 1 lot)")})
            else:
                ck.append({"name": "max_loss_trade", "ok": True, "msg": f"loss at stop ₹{loss:,.0f} within ₹{m:,.0f}"})
        if lim["daily_loss"]:
            m = lim["daily_loss"]
            bad = day_pnl <= -m
            ck.append({"name": "daily_loss", "ok": not bad, "msg": (f"today's loss ₹{-day_pnl:,.0f} reached your daily limit ₹{m:,.0f}: only exits until tomorrow"
                                                                   if bad else f"today ₹{day_pnl:+,.0f} (daily limit −₹{m:,.0f})")})
        if lim["max_trades"]:
            m = lim["max_trades"]
            n = out["trades_today"]
            ck.append({"name": "max_trades", "ok": n < m, "msg": f"{n} of {m} trades used today" + ("" if n < m else ": limit reached")})
    out["status"] = "BLOCK" if any(not x["ok"] for x in ck) else "PASS"
    return out


def _event(book: dict, kind: str, text: str, now: datetime, key: str | None = None) -> None:
    ev = book.setdefault("events", [])
    ev.append({"id": key or f"{kind}:{now.isoformat(timespec='seconds')}:{len(ev)}", "ts": now.isoformat(timespec="seconds"), "kind": kind, "text": text})
    book["events"] = ev[-100:]


def cancel(root, oid: str, now: datetime | None = None) -> bool:
    with _LOCK:
        book = load(root)
        n = _close_pending(book, lambda p: p["id"] == oid, "cancelled", now or datetime.now())
        if n:
            save(root, book)
        return bool(n)


def _match(book: dict, prices: dict, now: datetime) -> int:
    """Fill / trigger pending orders against live prices. Returns how many filled."""
    filled = 0
    for p in list(book.get("pending", [])):
        if p not in book["pending"]:
            continue  # cancelled by its other leg in this same pass
        ltp = prices.get(inst_key(p))
        if not ltp:
            continue
        buy = p["side"] == "BUY"
        t = p["order_type"]
        if t in ("SL", "SL-M") and not p.get("triggered"):
            if (ltp >= p["trigger"]) if buy else (ltp <= p["trigger"]):
                p["triggered"] = now.isoformat(timespec="seconds")
            else:
                continue
        if t in ("SL-M",):
            go = True
        elif t in ("LIMIT", "SL"):
            go = (ltp <= p["price"]) if buy else (ltp >= p["price"])
        else:
            go = True
        if not go:
            continue
        if p.get("tag") in ("sl", "target"):  # exit legs never open a new position
            held = positions(book["orders"])[0].get(inst_key(p), {}).get("qty", 0)
            room = held if not buy else -held
            if room <= 0:
                _close_pending(book, lambda x: x.get("group") == p.get("group"), "cancelled (position already closed)", now)
                continue
            p = p | {"qty": min(p["qty"], room)}
        book["pending"] = [x for x in book["pending"] if x["id"] != p["id"]]
        before = positions(book["orders"])[0].get(inst_key(p), {})
        _fill(book, p | {"auto": {"sl": "stop loss hit", "target": "target hit"}.get(p.get("tag"))}, ltp, now)
        filled += 1
        if p.get("tag") in ("sl", "target"):
            pnl = (ltp - before.get("avg", ltp)) * p["qty"] * (1 if not buy else -1)
            _event(book, "stop" if p["tag"] == "sl" else "target",
                   f"{'🛑 Stop loss' if p['tag'] == 'sl' else '🎯 Target'} hit: {'bought' if buy else 'sold'} {p['qty']:g} {p.get('label') or p['symbol']} "
                   f"at ₹{ltp:,.2f} ({'+' if pnl >= 0 else '−'}₹{abs(pnl):,.0f} before charges)", now, key=f"fill:{p['id']}")
        elif p.get("tag") == "entry":
            _event(book, "filled", f"Order filled: {'bought' if buy else 'sold'} {p['qty']:g} {p.get('label') or p['symbol']} at ₹{ltp:,.2f}",
                   now, key=f"fill:{p['id']}")
    return filled


def expire_day_orders(book: dict, now: datetime) -> int:
    """DAY orders end at 15:30 (or on a later day); intraday exit legs end with the 15:20 square-off."""
    hm = now.hour * 100 + now.minute
    today = now.date().isoformat()
    n = _close_pending(book, lambda p: p.get("validity", "DAY") == "DAY" and (p["ts"][:10] < today or hm >= 1530), "expired (end of day)", now)
    if n:
        _event(book, "expired", f"{n} open order{'s' if n > 1 else ''} expired at the end of the day", now)
    return n


def process(root, price_of, now: datetime, is_open: bool) -> int:
    """One engine tick: expire DAY orders, then match pending orders against live prices. price_of(list) -> {inst_key: ltp}."""
    with _LOCK:
        book = load(root)
        if not book.get("pending"):
            return 0
        changed = expire_day_orders(book, now)
        before = json.dumps(book["pending"], sort_keys=True)
        n = 0
        if is_open and book["pending"]:
            n = _match(book, price_of(book["pending"]), now)
        if changed or n or before != json.dumps(book["pending"], sort_keys=True):
            save(root, book)
        return n


def mis_deadline(opened: str) -> datetime:
    """Intraday positions close at 15:20 of the session they were opened in (after-hours orders: the next weekday)."""
    t = datetime.fromisoformat(opened)
    d = t.date()
    if t.hour * 100 + t.minute >= 1520 or d.weekday() >= 5:
        d += timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
    return datetime.combine(d, datetime.min.time()).replace(hour=15, minute=20)


def due_square_offs(book: dict, now: datetime) -> list[dict]:
    """Open MIS positions past their 15:20 deadline, and F&O contracts past expiry."""
    out = []
    for p in positions(book["orders"])[0].values():
        if p["qty"] == 0:
            continue
        mis = p["product"] == "MIS" and now >= mis_deadline(p["opened"])
        expired = bool(p.get("expiry")) and str(p["expiry"]) < now.date().isoformat()
        if mis or expired:
            out.append(p | {"reason": "expired" if expired else "intraday square-off"})
    return out


def square_off(root, price_of, now: datetime) -> int:
    """Close due positions at price_of(position) (falls back to the last trade price). Returns count."""
    with _LOCK:
        book = load(root)
        due = due_square_offs(book, now)
        for p in due:
            px = price_of(p) or p["last_price"]
            side = "SELL" if p["qty"] > 0 else "BUY"
            q = abs(p["qty"])
            book["orders"].append({"kind": p["kind"], "side": side, "product": p["product"], "qty": q, "lot": p["lot"], "symbol": p["symbol"],
                                   "label": p["label"], "neo": p["neo"], "expiry": p["expiry"], "underlying": p.get("underlying"),
                                   "id": f"{int(time.time() * 1000):x}{len(book['orders'])}", "ts": datetime.now().isoformat(timespec="seconds"),
                                   "price": round(float(px), 2), "after_hours": False, "auto": p["reason"],
                                   "charges": charges(p["kind"], p["product"], side, q, float(px))})
            pnl = (float(px) - p["avg"]) * p["qty"]
            _event(book, "squareoff", f"⏰ {'Intraday square-off' if p['reason'] != 'expired' else 'Expired'}: {'sold' if side == 'SELL' else 'bought'} {q:g} "
                   f"{p['label']} at ₹{float(px):,.2f} ({'+' if pnl >= 0 else '−'}₹{abs(pnl):,.0f} before charges)", now)
        if due:
            keys = {p["key"] for p in due}
            _close_pending(book, lambda x: inst_key(x) in keys and (x["product"] == "MIS" or x.get("expiry")), "cancelled (position squared off)", now)
            save(root, book)
        return len(due)
