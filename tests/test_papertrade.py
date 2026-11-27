from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.live import papertrade as pt

H = {"X-MarketMind": "1"}


def _o(side, qty, price, product="CNC", kind="equity", sym="AAA", **kw):
    o = pt.validate({"kind": kind, "side": side, "qty": qty, "symbol": sym, "product": product, **kw})
    return o | {"price": price, "ts": kw.get("ts", "2026-10-26T10:00:00"), "charges": pt.charges(o["kind"], o["product"], side, qty, price)}


def test_charges_delivery_and_option():
    c = pt.charges("equity", "CNC", "BUY", 100, 1000)  # ₹1,00,000 delivery buy
    assert c["brokerage"] == 20 and c["stt"] == 100 and c["stamp"] == 15 and c["dp"] == 0
    s = pt.charges("option", "NRML", "SELL", 75, 100)  # ₹7,500 premium
    assert s["brokerage"] == 20 and s["stt"] == 7.5 and s["stamp"] == 0
    assert s["total"] == pytest.approx(sum(v for k, v in s.items() if k != "total"), abs=0.02)


def test_positions_average_cost_and_flip():
    pos, realised = pt.positions([_o("BUY", 10, 100, "MIS"), _o("BUY", 10, 110, "MIS"), _o("SELL", 5, 120, "MIS")])
    p = next(iter(pos.values()))
    assert p["qty"] == 15 and p["avg"] == pytest.approx(105) and realised == pytest.approx(75)
    pos, realised = pt.positions([_o("BUY", 10, 100, "MIS"), _o("SELL", 15, 90, "MIS")])  # close 10 at a loss, then short 5
    p = next(iter(pos.values()))
    assert p["qty"] == -5 and p["avg"] == 90 and realised == pytest.approx(-100)


def test_validation_rules(tmp_path):
    with pytest.raises(ValueError, match="lot size"):
        pt.validate({"kind": "option", "side": "BUY", "qty": 10, "lot": 75, "symbol": "X", "neo": "nse_fo|1"})
    with pytest.raises(ValueError, match="short selling"):
        pt.place(tmp_path, {"kind": "equity", "side": "SELL", "qty": 1, "symbol": "AAA", "product": "CNC"}, 100, False)


def test_mis_square_off_and_expiry(tmp_path):
    pt.place(tmp_path, {"kind": "equity", "side": "BUY", "qty": 10, "symbol": "AAA", "product": "MIS"}, 100, False)
    pt.place(tmp_path, {"kind": "option", "side": "BUY", "qty": 75, "lot": 75, "symbol": "NIFTY 24000 CE", "neo": "nse_fo|1",
                        "expiry": "2000-01-06"}, 50, False)
    today = datetime.now()
    assert pt.mis_deadline("2026-10-26T10:00:00") == datetime(2026, 10, 26, 15, 20)
    assert pt.mis_deadline("2026-10-23T16:00:00") == datetime(2026, 10, 26, 15, 20)  # Friday evening -> Monday
    n = pt.square_off(tmp_path, lambda p: 110 if p["kind"] == "equity" else None, today.replace(year=today.year + 1))
    assert n == 2
    s = pt.summary(pt.load(tmp_path), {})
    assert not s["positions"] and s["realised"] == pytest.approx(100)


def test_api_order_preview_place_reset(tmp_path):
    c = TestClient(create_app(tmp_path, "runs", neo=None))
    body = {"kind": "equity", "side": "BUY", "symbol": "AAA", "qty": 10, "product": "CNC", "price_hint": 200}
    assert c.post("/api/papertrade/order", json=body).status_code == 403  # write header required
    r = c.post("/api/papertrade/order", json=body | {"preview": True}, headers=H).json()
    assert r["price"] == 200 and r["after_hours"] and not pt.load(tmp_path)["orders"]
    c.post("/api/papertrade/order", json=body, headers=H).raise_for_status()
    d = c.get("/api/papertrade").json()
    assert len(d["positions"]) == 1 and d["positions"][0]["qty"] == 10 and d["cash"] < d["capital"] - 2000
    assert c.post("/api/papertrade/order", json=body | {"side": "SELL", "qty": 11}, headers=H).status_code == 422
    c.post("/api/papertrade/reset", json={"capital": 500000}, headers=H).raise_for_status()
    d = c.get("/api/papertrade").json()
    assert d["capital"] == 500000 and not d["orders"]
