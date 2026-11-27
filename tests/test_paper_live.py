import numpy as np
import pandas as pd

from backend.intraday import paper


def _snap(label="10:15", n=10, ban=None):
    cards = []
    for i in range(n):
        p_long, p_short = 0.40 + i * 0.03, 0.42
        cards.append({"symbol": f"S{i}", "price": 100.0, "lot": 100, "reasons": ["x"],
                      "warn": ["In F&O ban: no new positions"] if ban == i else [],
                      "plans": {"long": {"p": p_long, "line": 0.50, "base": 0.44, "variant": "long_s05_t10"},
                                "short": {"p": p_short, "line": 0.55, "base": 0.47, "variant": "short_close"}}})
    return {"mode": "live", "date": "2026-10-26", "times": [label], "by_time": {label: cards}}


def test_label_to_hm():
    assert paper.label_to_hm("9:45") == 940 and paper.label_to_hm("10:00") == 955 and paper.label_to_hm("14:15") == 1410


def test_open_rules_ban_cap_and_idempotent(tmp_path):
    snap = _snap(ban=9)  # S9 has the best score but is banned
    new = paper.open_from_snapshot(snap, tmp_path)
    exam = [t for t in new if t["rule"] == "exam_rule"]
    top8 = [t for t in new if t["rule"] == "top8"]
    assert [t["symbol"] for t in exam] == ["S8", "S7", "S6"]  # >= line 0.50, S9 banned, max 3 a day
    # v2 safety rules: 1% stop / 2% target on every automatic stock trade
    assert exam[0]["stop_pct"] == 0.010 and exam[0]["target_pct"] == 0.020 and exam[0]["decision_hm"] == 1010 and exam[0]["rules_v"] == 3
    assert exam[0]["lot"] == 5000 and exam[0]["lot_size"] == 100  # v3: ~Rs 5 lakh (price 100 x lot 100 x 50 lots)
    # v2: only picks whose chance beats normal (base 0.44): S0 (0.40) and S1 (0.43) are skipped,
    # and no stock the exam rule already bought (S8, S7, S6)
    assert [t["symbol"] for t in top8] == ["S5", "S4", "S3", "S2"]
    assert [t["rank"] for t in top8] == list(range(1, 5))
    assert paper.open_from_snapshot(snap, tmp_path) == []  # same snapshot again adds nothing
    assert paper.open_from_snapshot({**snap, "mode": "replay"}, tmp_path) == []


def test_v3_max_four_a_side_and_big_lots(tmp_path):
    snap = _snap(n=12)
    cards = snap["by_time"]["10:15"]
    for c in cards:  # make every stock a strong BUY, so a one-way basket would be 8 longs
        c["plans"]["long"]["p"] = 0.60 + int(c["symbol"][1:]) * 0.001
        c["plans"]["long"]["line"] = 0.99
    cards[11]["lot"] = 20000  # one lot worth Rs 20 lakh -> skipped
    top8 = [t for t in paper.open_from_snapshot(snap, tmp_path) if t["rule"] == "top8"]
    assert len(top8) == 4 and all(t["side"] == "long" for t in top8) and "S11" not in {t["symbol"] for t in top8}


def test_v2_skips_results_and_ex_date(tmp_path):
    snap = _snap()
    cards = snap["by_time"]["10:15"]
    cards[9]["warn"] = ["Results today"]
    cards[8]["warn"] = ["Ex-date today"]
    new = paper.open_from_snapshot(snap, tmp_path)
    syms = {t["symbol"] for t in new}
    assert "S9" not in syms and "S8" not in syms
    assert [t["symbol"] for t in new if t["rule"] == "exam_rule"] == ["S7", "S6", "S5"]


def test_mark_live_stop_and_target(tmp_path):
    from datetime import datetime

    book = paper.load_book(tmp_path)
    base = {"date": "2026-10-27", "status": "open", "kind": "future", "stop_pct": 0.01, "target_pct": 0.02, "price_at_signal": 100.0, "lot": 1}
    book["trades"] = [dict(base, id="a", symbol="A", side="long"), dict(base, id="b", symbol="B", side="short"), dict(base, id="c", symbol="C", side="long")]
    paper.save_book(tmp_path, book)

    class N:
        def stock_quotes(self, syms):
            return {"A": {"ltp": 98.9}, "B": {"ltp": 97.5}, "C": {"ltp": 100.5}}

    assert paper.mark_live(N(), tmp_path, datetime(2026, 10, 27, 11, 5)) == 2
    t = {x["id"]: x for x in paper.load_book(tmp_path)["trades"]}
    assert t["a"]["hit"] == {"reason": "stop-loss", "price": 99.0, "time": "11:05"}
    assert t["b"]["hit"]["reason"] == "target" and t["b"]["hit"]["price"] == 98.0 and "hit" not in t["c"]
    assert paper.mark_live(N(), tmp_path, datetime(2026, 10, 27, 11, 6)) == 0  # recorded once


def _candles(path):
    hm = []
    t = 9 * 60 + 15
    while t <= 15 * 60 + 25:
        hm.append((t // 60) * 100 + t % 60)
        t += 5
    o = np.interp(range(len(hm)), [0, len(hm) - 1], [path[0], path[1]])
    return pd.DataFrame({"hm": hm, "open": o, "high": o * 1.001, "low": o * 0.999, "close": o})


def test_settle_long_target_and_costs():
    t = {"kind": "future", "side": "long", "stop_pct": 0.005, "target_pct": 0.01, "decision_hm": 1010, "lot": 100, "status": "open"}
    s = paper.settle_trade(t, _candles((100, 103)))
    assert s["status"] == "closed" and s["exit_reason"] == "target"
    assert abs(s["gross"] - 0.01) < 1e-9 and s["net"] < s["gross"] and s["rs"] == s["net"] * s["entry"] * 100


def test_settle_short_hold_and_incomplete():
    t = {"kind": "future", "side": "short", "stop_pct": None, "target_pct": None, "decision_hm": 1010, "lot": 10, "status": "open"}
    s = paper.settle_trade(t, _candles((100, 99)))
    assert s["exit_reason"] == "15:15 square-off" and s["gross"] > 0
    assert paper.settle_trade(t, _candles((100, 99)).head(30)) is None  # no 15:10 candle yet


def test_settle_option_and_report(tmp_path):
    t = {"id": "x", "date": "2026-10-26", "rule": "option", "kind": "option", "decision_hm": 1010, "lot": 75, "status": "open"}
    s = paper.settle_trade(t, _candles((100, 120)))
    assert s["net"] > 0 and s["rs"] > 0
    paper.save_book(tmp_path, {"trades": [s], "days": {}})
    rep = paper.report(tmp_path, tmp_path)
    assert rep["by_rule"]["option"]["trades"] == 1 and rep["live_gate"]["open"] is False
    assert "1 trades" in paper.summary_line(rep)
