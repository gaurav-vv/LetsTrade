"""Groww-style paper order types: limit, SL, SL-M, attached stop loss + target (one cancels other), margin, expiry."""
from datetime import datetime

import pytest

from backend.live import papertrade as pt

T = datetime(2026, 10, 26, 10, 0)
EQ = {"kind": "equity", "symbol": "AAA", "product": "MIS"}


def key(o=EQ):
    return pt.inst_key(pt.validate(o | {"side": "BUY", "qty": 1}))


def tick(root, px, now=T):
    return pt.process(root, lambda items: {key(): px}, now, True)


def test_limit_waits_then_fills(tmp_path):
    r = pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 10, "order_type": "LIMIT", "price": 95}, ltp=100, is_open=True, now=T)
    assert r["status"] == "pending" and not pt.load(tmp_path)["orders"]
    assert tick(tmp_path, 97) == 0
    assert tick(tmp_path, 94.5) == 1
    b = pt.load(tmp_path)
    assert b["orders"][0]["price"] == 94.5 and not b["pending"]


def test_marketable_limit_fills_now(tmp_path):
    r = pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 1, "order_type": "LIMIT", "price": 105}, ltp=100, is_open=True, now=T)
    assert r["status"] == "filled" and r["order"]["price"] == 100


def test_stop_orders_and_validation(tmp_path):
    with pytest.raises(ValueError, match="above the current price"):
        pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 1, "order_type": "SL-M", "trigger": 99}, ltp=100, is_open=True, now=T)
    pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 1, "order_type": "SL", "trigger": 102, "price": 103}, ltp=100, is_open=True, now=T)
    assert tick(tmp_path, 101) == 0
    assert tick(tmp_path, 102.5) == 1  # triggered and inside the limit
    pt.submit(tmp_path, EQ | {"side": "SELL", "qty": 1, "order_type": "SL-M", "trigger": 98}, ltp=100, is_open=True, now=T)
    assert tick(tmp_path, 97.9) == 1
    assert len(pt.load(tmp_path)["orders"]) == 2


def test_stop_loss_and_target_one_cancels_other(tmp_path):
    r = pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 10, "sl": 95, "target": 110}, ltp=100, is_open=True, now=T)
    assert r["status"] == "filled"
    legs = pt.load(tmp_path)["pending"]
    assert {(l["tag"], l["side"], l["order_type"]) for l in legs} == {("sl", "SELL", "SL-M"), ("target", "SELL", "LIMIT")}
    assert tick(tmp_path, 104) == 0
    assert tick(tmp_path, 110.5) == 1  # target hit
    b = pt.load(tmp_path)
    assert not b["pending"] and b["orders"][-1]["auto"] == "target hit"
    assert pt.positions(b["orders"])[0][key()]["qty"] == 0
    assert any("other leg" in h["status"] for h in b["history"])
    with pytest.raises(ValueError, match="stop loss must be below"):
        pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 1, "sl": 101}, ltp=100, is_open=True, now=T)


def test_legs_never_flip_a_closed_position(tmp_path):
    pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 5, "sl": 95}, ltp=100, is_open=True, now=T)
    pt.submit(tmp_path, EQ | {"side": "SELL", "qty": 5}, ltp=101, is_open=True, now=T)  # exited by hand
    assert tick(tmp_path, 94) == 0
    b = pt.load(tmp_path)
    assert not b["pending"] and pt.positions(b["orders"])[0][key()]["qty"] == 0


def test_margin_check_cancel_modify_and_day_expiry(tmp_path):
    pt.reset(tmp_path, 10_000)
    with pytest.raises(ValueError, match="not enough paper money"):
        pt.submit(tmp_path, {"kind": "equity", "symbol": "AAA", "product": "CNC", "side": "BUY", "qty": 200}, ltp=100, is_open=True, now=T)
    p = pt.submit(tmp_path, {"kind": "equity", "symbol": "AAA", "product": "MIS", "side": "BUY", "qty": 200}, ltp=100, is_open=True, now=T, preview=True)
    assert p["margin"] == pytest.approx(4000)  # intraday ~20%
    r = pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 10, "order_type": "LIMIT", "price": 90}, ltp=100, is_open=True, now=T)
    m = pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 10, "order_type": "LIMIT", "price": 92, "modify": r["order"]["id"]}, ltp=100, is_open=True, now=T)
    b = pt.load(tmp_path)
    assert [x["price"] for x in b["pending"]] == [92] and b["history"][-1]["status"] == "modified"
    assert pt.cancel(tmp_path, m["order"]["id"], T) and not pt.load(tmp_path)["pending"]
    pt.submit(tmp_path, EQ | {"side": "BUY", "qty": 1, "order_type": "LIMIT", "price": 90}, ltp=100, is_open=True, now=T)
    pt.process(tmp_path, lambda items: {}, T.replace(hour=15, minute=31), False)
    assert not pt.load(tmp_path)["pending"] and pt.load(tmp_path)["history"][-1]["status"].startswith("expired")
