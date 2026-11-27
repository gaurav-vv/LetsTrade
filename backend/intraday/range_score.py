"""Live scorecard for the 80% likely ranges (and the 50% / 90% bands).

Every live radar snapshot gives each F&O stock a range for "the next hour" and "by 15:15". save_day() keeps the
whole day's ranges in data/live/ranges/YYYY-MM-DD.json (radar.json only holds the latest day). score() runs in the
evening job, after the day's 5-min candles are downloaded: for every range it checks whether the real price ended
inside it, and writes data/state/range_score.json. A band is honest if it holds about as often as it promises
(80% band ~80% of the time); much more means it is too wide, much less means too narrow.

Checked price: "next hour" = close of the 5-min candle that ends one hour after the decision time (e.g. 9:45 -> the
10:40 candle, i.e. the 10:45 price); "by 15:15" = close of the 15:10 candle (the 15:15 price).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

import pandas as pd

log = logging.getLogger("marketmind")
BANDS = ("50", "80", "90")
DIR = "data/live/ranges"
OUT = "range_score.json"


def save_day(snap: dict, root: str | Path) -> Path | None:
    """Keep every range the radar showed today (overwrites the day's file with the full day so far)."""
    if snap.get("mode") != "live" or not snap.get("times"):
        return None
    day: dict = {}
    for lab, cards in (snap.get("by_time") or {}).items():
        rows = []
        for c in cards or []:
            rg = c.get("range") or {}
            if not rg or not c.get("price"):
                continue
            rows.append({"s": c["symbol"], "p": c["price"], **{k: {b: rg[k][b] for b in BANDS if b in rg[k]} for k in ("hour", "close") if k in rg}})
        if rows:
            day[lab] = rows
    if not day:
        return None
    p = Path(root) / DIR / f"{snap['date']}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"date": snap["date"], "by_time": day}), encoding="utf-8")
    tmp.replace(p)
    return p


def _label_hm(label: str, plus_min: int = 0) -> int:
    h, m = (int(x) for x in label.split(":"))
    t = h * 60 + m + plus_min
    return (t // 60) * 100 + t % 60


def _day_closes(root: Path, sym: str, day: str, cache: dict) -> dict[int, float]:
    """{candle start HHMM: close} for one symbol on one day (from the cached 5-min files)."""
    k = (sym, day)
    if k not in cache:
        base = Path(root) / "data/intraday/5min"
        p = next((q for q in (base / f"{sym}.parquet", base / f"IDX_{sym}.parquet") if q.exists()), None)
        out: dict[int, float] = {}
        if p is not None:
            df = pd.read_parquet(p, columns=["t", "close"])
            t = pd.to_datetime(df["t"])
            if getattr(t.dt, "tz", None) is not None:
                t = t.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
            m = t.dt.strftime("%Y-%m-%d") == day
            out = dict(zip((t[m].dt.hour * 100 + t[m].dt.minute).tolist(), df.loc[m, "close"].astype(float).tolist()))
        cache[k] = out
    return cache[k]


def score_file(root: str | Path, path: Path) -> dict | None:
    """{"hour": {"80": [held, n], ...}, "close": {...}, "stocks": n} for one saved day, or None if candles are missing."""
    d = json.loads(path.read_text(encoding="utf-8"))
    day, cache = d["date"], {}
    res = {k: {b: [0, 0] for b in BANDS} for k in ("hour", "close")}
    seen_close, stocks = set(), set()
    for lab, rows in d["by_time"].items():
        hour_end = _label_hm(lab, 55)  # candle that closes one hour after the decision time
        for r in rows:
            closes = _day_closes(Path(root), r["s"], day, cache)
            if not closes:
                continue
            stocks.add(r["s"])
            if "hour" in r and hour_end in closes:
                px = closes[hour_end]
                for b, (lo, hi) in r["hour"].items():
                    res["hour"][b][0] += int(lo <= px <= hi)
                    res["hour"][b][1] += 1
            if "close" in r and 1510 in closes:
                px = closes[1510]
                for b, (lo, hi) in r["close"].items():
                    res["close"][b][0] += int(lo <= px <= hi)
                    res["close"][b][1] += 1
                seen_close.add(r["s"])
    if not seen_close:
        return None  # the day's candles aren't downloaded yet: try again next evening
    res["stocks"] = len(stocks)
    return res


def score(root: str | Path = ".", state: str | Path = "data/state", rescore: bool = False) -> dict:
    """Score every saved day not scored yet (or all with rescore) and write data/state/range_score.json."""
    root, state = Path(root), Path(state)
    out_p = state / OUT
    old = json.loads(out_p.read_text(encoding="utf-8")) if out_p.exists() and not rescore else {}
    days = dict(old.get("days") or {})
    for p in sorted((root / DIR).glob("*.json")):
        day = p.stem
        if day in days and not rescore:
            continue
        try:
            r = score_file(root, p)
        except Exception as exc:  # noqa: BLE001 - one bad day must not stop the rest
            log.warning("range score %s: %s", day, exc)
            continue
        if r is not None:
            days[day] = r
    out = {"days": dict(sorted(days.items())), "updated": datetime.now().isoformat(timespec="seconds")}
    state.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(out), encoding="utf-8")
    return out


def summary(sc: dict, months: int = 3) -> dict:
    """Totals per month (newest first) and for all days: held share per band, for 'hour' and 'close'."""
    def add(acc, r):
        for k in ("hour", "close"):
            for b in BANDS:
                h, n = (r.get(k) or {}).get(b, [0, 0])
                acc[k][b][0] += h
                acc[k][b][1] += n
        acc["days"] += 1
        return acc

    blank = lambda: {"hour": {b: [0, 0] for b in BANDS}, "close": {b: [0, 0] for b in BANDS}, "days": 0}  # noqa: E731
    by_m: dict = {}
    total = blank()
    for day, r in (sc.get("days") or {}).items():
        add(by_m.setdefault(day[:7], blank()), r)
        add(total, r)

    def fmt(acc):
        return {"days": acc["days"], **{k: {b: {"held": (h / n if n else None), "n": n} for b, (h, n) in acc[k].items()} for k in ("hour", "close")}}

    return {"months": [{"month": m, **fmt(a)} for m, a in sorted(by_m.items(), reverse=True)[:months]], "all": fmt(total),
            "last_day": max(sc.get("days") or {"": 0}) or None, "updated": sc.get("updated")}
