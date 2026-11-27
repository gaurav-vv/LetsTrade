"""Live intraday radar: scores every F&O stock at each decision time (market hours) with the trained model.

- Market open: fetch today's 5-min candles from Kotak (read-only), build the same features as in training,
  score, write data/state/radar.json, and append the snapshot to data/live/recorder/YYYY-MM-DD.parquet
  (a forward record so the live hit rate can be checked later, plus NIFTY/BANKNIFTY option-chain PCR).
- Market closed: "replay" the last session from cached candles and show what the radar said AND what happened.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from backend.intraday import data as idata
from backend.intraday import features, model, paper

log = logging.getLogger("marketmind")
IST_OFFSET = timedelta(hours=5, minutes=30)


def _fo_symbols(root: Path) -> list[str]:
    p = root / "data/nse/fo_stocks.csv"
    return pd.read_csv(p)["symbol"].tolist() if p.exists() else []


def _trim(df: pd.DataFrame, days: int = 35) -> pd.DataFrame:
    d = df["t"].dt.normalize()
    keep = sorted(d.unique())[-days:]
    return df[d.isin(keep)]


def _warn(r) -> list[str]:
    w = []
    if r.get("ev_results_today") == 1:
        w.append("Results today")
    if r.get("ev_results_prev") == 1:
        w.append("Results just out")
    if r.get("ev_ex_date") == 1:
        w.append("Ex-date today")
    if r.get("ev_ban") == 1:
        w.append("In F&O ban: no new positions")
    if r.get("m_event_day") == 1:
        w.append("RBI/Budget day")
    return w


def _plan_scores(X: pd.DataFrame, sb: dict | None) -> dict[str, tuple[dict, list]]:
    """Best long and best short trade plan (picked on validation) and their scores for each row."""
    if not sb:
        return {}
    from backend.intraday.strategy import score_variant

    rep_v = sb.get("_report_variants") or {}
    out = {}
    for side in ("long", "short"):
        keys = [k for k, v in sb["variants"].items() if v["side"] == side and v.get("line") is not None]
        if not keys:
            continue
        k = sb["chosen"] if sb.get("chosen") in keys else max(keys, key=lambda k: (rep_v.get(k) or {}).get("mean_net", -1))
        out[side] = (dict(sb["variants"][k], key=k), list(score_variant(sb, k, X)))
    return out


def _cards(X: pd.DataFrame, sc, bundle: dict, lots: dict, with_outcome: bool, plans: dict | None = None,
           chosen: str | None = None, sb_open: bool = False, state: str | Path = "data/state") -> list[dict]:
    rt = bundle["costs_round_trip"]
    line = bundle.get("threshold")
    out = []
    try:
        from backend.intraday import ranges

        rg = ranges.bands(X, state)
    except Exception as exc:  # noqa: BLE001 - ranges are extra; never break the radar
        log.warning("ranges: %s", exc)
        rg = [{} for _ in range(len(X))]
    for i, ((_, r), p) in enumerate(zip(X.iterrows(), sc)):
        atr = r.get("avg_range_10")
        px = float(r["close"])
        stop = px * (1 - max(0.004, min(0.02, (atr or 0.02) * 0.5)))
        c = {"symbol": r["symbol"], "sector": r.get("sector"), "price": px, "score": float(p),
             "above_line": bool(line is not None and p >= line), "ret_open": r.get("ret_open"), "dist_vwap": r.get("dist_vwap"),
             "vol_vs_usual": r.get("vol_vs_usual"), "lot": lots.get(r["symbol"]), "reasons": model.reasons(r), "warn": _warn(r),
             "plan": {"entry": px, "stop": round(stop, 2), "exit": "15:15 square-off", "risk_pct": 1 - stop / px}, "range": rg[i]}
        if plans:
            c["plans"] = {}
            for side, (v, ps) in plans.items():
                st_, tg = v.get("stop"), v.get("target")
                sgn = 1 if side == "long" else -1
                c["plans"][side] = {"p": float(ps[i]), "line": v.get("line"), "base": v.get("base_rate_test"), "variant": v["key"],
                                    "above": bool(sb_open and v["key"] == chosen and ps[i] >= v["line"] and r.get("ev_ban") != 1),
                                    "stop": round(px * (1 - sgn * st_), 2) if st_ else None,
                                    "target": round(px * (1 + sgn * tg), 2) if tg else None}
        if with_outcome and pd.notna(r.get("fwd")):
            c["outcome"] = {"fwd": float(r["fwd"]), "net": float(r["fwd"] - rt), "hit": bool(r["fwd"] > rt)}
        out.append(c)
    return sorted(out, key=lambda c: -c["score"])


def snapshot(root: str | Path = ".", state: str | Path = "data/state", neo=None, now: datetime | None = None) -> dict:
    root, state = Path(root), Path(state)
    bundle = model.load(state / "fo_model" / "model.pkl")
    if bundle is None:
        raise RuntimeError("no F&O model yet - run `marketmind fo-model`")
    rep = json.loads((state / "fo_model.json").read_text(encoding="utf-8")) if (state / "fo_model.json").exists() else {}
    lots_p = root / "data/nse/fo_stocks.csv"
    lots = dict(pd.read_csv(lots_p)[["symbol", "lot"]].values) if lots_p.exists() else {}
    syms = _fo_symbols(root)
    cache = root / "data/intraday/5min"
    hist = {s: _trim(df) for s, df in idata.load(cache).items() if s in set(syms) | {"NIFTY"}}
    live = neo is not None and neo.is_open()
    if live:
        today = neo.clock().date()
        u = neo._underlying("NIFTY")
        tokens = neo.stock_tokens()
        targets = [("NIFTY", f"{u.seg}|{u.token}")] + [(s, f"nse_cm|{tokens[s]}") for s in syms if s in tokens]
        for s, ns in targets:
            try:
                t = idata.clean(neo.history(ns, "5min", today, today))
            except Exception as exc:  # noqa: BLE001
                log.warning("radar %s: %s", s, exc)
                continue
            old = hist.get(s)
            hist[s] = pd.concat([old[old["t"].dt.normalize() < pd.Timestamp(today)], t], ignore_index=True) if old is not None else t
        nowl = neo.clock().replace(tzinfo=None)
        closed_hm = [h for h in features.DECISION_HM if (datetime.combine(nowl.date(), datetime.min.time()) +
                                                         timedelta(hours=h // 100, minutes=h % 100 + 5)) <= nowl]
        hm = closed_hm[-1] if closed_hm else None
        if hm is None:
            return {"mode": "waiting", "message": "First score at 9:45 (after the 9:40 candle closes).", "gate": _gate(bundle, rep),
                    "generated": datetime.now().isoformat(timespec="seconds")}
        X = features.build(hist, root, label=False, decision_hm=closed_hm)
        X = X[X["date"] == pd.Timestamp(today)]
        mode = "live"
    else:
        X = features.build(hist, root, label=True)
        last = X["date"].max()
        X = X[X["date"] == last]
        mode = "replay"
    if X.empty:
        return {"mode": mode, "message": "No candles to score yet.", "gate": _gate(bundle, rep)}
    sc = model.score(bundle, X)
    sb = model.load(state / "fo_strategy" / "model.pkl")
    srep = json.loads((state / "fo_strategy.json").read_text(encoding="utf-8")) if (state / "fo_strategy.json").exists() else {}
    if sb:
        sb["_report_variants"] = {k: v.get("validation") for k, v in (srep.get("variants") or {}).items()}
    times = sorted(X["hm"].unique())
    by_time = {}
    for hm in times:
        m = (X["hm"] == hm).to_numpy()
        plans = _plan_scores(X[m], sb) if sb else {}
        by_time[f"{hm // 100}:{hm % 100 + 5:02d}" if hm % 100 + 5 < 60 else f"{hm // 100 + 1}:00"] = _cards(
            X[m], sc[m], bundle, lots, mode == "replay", plans, sb.get("chosen") if sb else None, bool(sb and sb.get("gate_open")), state)
    out = {"mode": mode, "date": str(X["date"].iloc[0].date()), "times": list(by_time), "by_time": by_time,
           "gate": _gate(bundle, rep), "generated": datetime.now().isoformat(timespec="seconds")}
    if mode == "replay":
        allc = [c for v in by_time.values() for c in v]
        taken = {}
        for t in by_time.values():
            for c in t:
                line = bundle.get("validation_threshold")
                if line is not None and c["score"] >= line and c["symbol"] not in taken:
                    taken[c["symbol"]] = c
        hits = [c["outcome"]["hit"] for c in taken.values() if "outcome" in c]
        out["replay_summary"] = {"scored": len(allc), "above_validation_line": len(taken),
                                 "hit_rate": sum(hits) / len(hits) if hits else None,
                                 "avg_net": (sum(c["outcome"]["net"] for c in taken.values()) / len(taken)) if taken else None}
    return out


def _gate(bundle: dict, rep: dict) -> dict:
    g = rep.get("gate", {})
    t = rep.get("test", {})
    return {"open": bool(bundle.get("gate_open")), "threshold": bundle.get("threshold"), "validation_threshold": bundle.get("validation_threshold"),
            "reasons": g.get("reasons", []), "auc": t.get("auc"), "test_period": rep.get("periods", {}).get("test")}


def record(snap: dict, root: Path, neo=None) -> None:
    """Forward record (Group B): every live score + index option-chain PCR, one parquet per day."""
    if snap.get("mode") != "live":
        return
    try:  # the whole day's ranges, for the evening range scorecard
        from backend.intraday import range_score

        range_score.save_day(snap, root)
    except Exception as exc:  # noqa: BLE001 - never stop the radar
        log.warning("range save: %s", exc)
    last_t = snap["times"][-1]
    rows = [{"time": last_t, "symbol": c["symbol"], "score": c["score"], "price": c["price"]} for c in snap["by_time"][last_t]]
    if neo is not None:
        for k in ("NIFTY", "BANKNIFTY"):
            try:
                ch = neo.option_chain(k, None, 20)
                rows.append({"time": snap["times"][-1], "symbol": k, "score": None, "price": ch.get("spot"), "pcr": ch.get("pcr"),
                             "max_pain": ch.get("max_pain")})
            except Exception:  # noqa: BLE001
                pass
    d = root / "data/live/recorder"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{snap['date']}.parquet"
    df = pd.DataFrame(rows).assign(recorded=datetime.now().isoformat(timespec="seconds"))
    if p.exists():
        df = pd.concat([pd.read_parquet(p), df], ignore_index=True)
    df.to_parquet(p, index=False)


def background_loop(root: str | Path = ".", state: str | Path = "data/state") -> None:
    """For the dashboard: re-score shortly after each decision candle closes (10 times a day). Never raises."""
    root, state = Path(root), Path(state)
    try:
        from backend.live.kotak_neo import from_env

        neo = from_env(root / "data/live")
    except Exception as exc:  # noqa: BLE001
        log.warning("radar thread off: %s", exc)
        return
    if neo is None or model.load(state / "fo_model" / "model.pkl") is None:
        return
    done: set[str] = set()
    chain_done: set[str] = set()
    extra_memo: dict = {}
    ev_day = None
    settle_day, settle_try = None, 0.0
    while True:
        try:
            now0 = neo.clock().replace(tzinfo=None)
            # once a day from 08:30: refresh the events calendar (today's F&O ban list, new results dates)
            if ev_day != now0.date() and now0.hour * 100 + now0.minute >= 830 and (root / "data/nse/events").exists():
                from backend.data import holidays as hol
                from backend.data.providers.nse_events import refresh_recent

                try:
                    neo.holidays = hol.load(root) or neo.holidays  # today a holiday? then the radar stays asleep
                except Exception as exc:  # noqa: BLE001
                    log.warning("holidays reload: %s", exc)
                try:
                    refresh_recent(root, now0.date(), log=log.info)
                except Exception as exc:  # noqa: BLE001
                    log.warning("events refresh: %s", exc)
                ev_day = now0.date()
            if neo.is_open():
                now = neo.clock().replace(tzinfo=None)
                due = [h for h in features.DECISION_HM
                       if datetime.combine(now.date(), datetime.min.time()) + timedelta(hours=h // 100, minutes=h % 100 + 5, seconds=20) <= now]
                key = f"{now.date()}:{due[-1]}" if due else None
                if key and key not in done:
                    snap = snapshot(root, state, neo)
                    (state / "radar.json").write_text(json.dumps(snap, default=str), encoding="utf-8")
                    record(snap, root, neo)
                    done.add(key)
                    try:
                        paper.open_from_snapshot(snap, root)
                        if due[-1] >= 1010:
                            paper.open_option(neo, root, state)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("paper open: %s", exc)
            # mark stop / target hits on open AI paper trades (shown live; exact fills at settlement)
            if neo.is_open():
                try:
                    paper.mark_live(neo, root, neo.clock().replace(tzinfo=None))
                except Exception as exc:  # noqa: BLE001
                    log.warning("paper mark: %s", exc)
            # build our own intraday option-chain history (NIFTY + BANKNIFTY every 5 min)
            if neo.is_open():
                from backend.live import chain_recorder

                chain_recorder.record(neo, root, neo.clock().replace(tzinfo=None), chain_done)
            # overnight + NIFTY strangle paper rules: open 15:21-15:28, settle next morning / after expiry
            try:
                from backend.intraday import paper_extra

                paper_extra.tick(neo, root, state, neo.clock().replace(tzinfo=None), extra_memo)
            except Exception as exc:  # noqa: BLE001
                log.warning("paper extra: %s", exc)
            # from 15:20: settle today's paper trades with the real 5-min candles (retries until done)
            hm0 = now0.hour * 100 + now0.minute
            if hm0 >= 1520 and settle_day != now0.date() and time.monotonic() - settle_try > 600:
                settle_try = time.monotonic()
                try:
                    paper.settle(neo, root)
                    if not any(t["status"] == "open" and t["date"] <= now0.date().isoformat() and t.get("kind") not in paper.EXTRA_KINDS
                               for t in paper.load_book(root)["trades"]):
                        settle_day = now0.date()
                except Exception as exc:  # noqa: BLE001
                    log.warning("paper settle: %s", exc)
            # your own Buy/Sell paper trades: intraday (MIS) square-off at 15:20, expired contracts closed
            try:
                from backend.live import papertrade as pt

                if pt.due_square_offs(pt.load(root), now0):
                    def _px(p):
                        if p["kind"] == "equity":
                            return (neo.stock_quotes([p["symbol"]]).get(p["symbol"]) or {}).get("ltp")
                        return (neo.contract_quote(p["neo"]) or {}).get("ltp") if p.get("neo") else None
                    pt.square_off(root, _px, now0)
            except Exception as exc:  # noqa: BLE001
                log.warning("manual paper square-off: %s", exc)
        except Exception as exc:  # noqa: BLE001
            log.warning("radar: %s", exc)
        time.sleep(30)


def run_radar(state: str | Path = "data/state", root: str | Path = ".", loop: bool = False, neo=None) -> int:
    root, state = Path(root), Path(state)
    if neo is None:
        from backend.live.kotak_neo import from_env

        neo = from_env(root / "data/live")
    done = set()
    while True:
        snap = snapshot(root, state, neo)
        (state / "radar.json").write_text(json.dumps(snap, default=str), encoding="utf-8")
        if snap.get("mode") == "live":
            key = snap["times"][-1]
            if key not in done:
                record(snap, root, neo)
                done.add(key)
        log.info("radar %s %s", snap.get("mode"), snap.get("times", [])[-1:] or snap.get("message"))
        if not loop or not (neo and neo.is_open()):
            return 0
        time.sleep(120)
