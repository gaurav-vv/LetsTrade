from datetime import datetime

import numpy as np
import pytest

from backend.intraday import options as opt


def test_black_scholes_and_implied_vol_roundtrip():
    p = float(opt.bs(100, 100, 7 / 365, 0.2, "CE"))
    assert 0.5 < p < 2.5
    assert abs(opt.implied_vol(p, 100, 100, 7 / 365, "CE") - 0.2) < 1e-3
    put = float(opt.bs(100, 100, 7 / 365, 0.2, "PE"))
    assert abs((p - put) - (100 - 100 * np.exp(-opt.RATE * 7 / 365))) < 1e-6  # put-call parity
    assert opt.implied_vol(0.0, 100, 100, 0.02, "CE") is None


def test_option_costs_reasonable():
    c = float(opt.option_cost(100.0, 75, 0.003))  # Rs 100 premium, NIFTY lot 75
    assert 0.8 < c < 1.5  # ~1% of premium per unit incl. slippage


def test_dists_and_calibration_shape():
    rng = np.random.default_rng(0)
    s = rng.uniform(0.3, 0.7, 20000)
    z = rng.normal((s - 0.5) * 2, 1)  # higher score -> higher moves
    d = opt.fit_dists(s, z)
    assert np.mean(opt.dist_for(d, 0.68)) > np.mean(opt.dist_for(d, 0.32))
    cal = opt.calibration(d, s, z)
    assert cal["ai_better"] and len(cal["by_k"]) == len(opt.K_GRID)


def _chain(spot=100.0):
    strikes = []
    for k in (95, 100, 105):
        strikes.append({"strike": k, "ce": {"ltp": float(opt.bs(spot, k, 3 / 365, 0.25, "CE"))},
                        "pe": {"ltp": float(opt.bs(spot, k, 3 / 365, 0.25, "PE"))}})
    return {"spot": spot, "expiry": "2026-10-27", "lot_size": 100, "strikes": strikes}


def test_annotate_chain_probabilities():
    rng = np.random.default_rng(1)
    s = rng.uniform(0.3, 0.7, 20000)
    d = opt.fit_dists(s, rng.normal((s - 0.5) * 3, 1))
    now = datetime(2026, 10, 24, 11, 0)
    bull, bear = _chain(), _chain()
    hb = opt.annotate_chain(bull, d, 0.69, 0.02, now)
    opt.annotate_chain(bear, d, 0.31, 0.02, now)
    assert hb["available"] and hb["minutes_left"] == 255
    ce_bull, ce_bear = bull["strikes"][1]["ce"]["ai"], bear["strikes"][1]["ce"]["ai"]
    assert ce_bull["p"] > ce_bear["p"]                         # bullish score -> calls more likely to profit
    assert bear["strikes"][1]["pe"]["ai"]["p"] > bull["strikes"][1]["pe"]["ai"]["p"]
    assert 0 <= ce_bull["p_normal"] <= 1 and ce_bull["breakeven"] is not None and ce_bull["breakeven"] > 0
    assert 0.15 < bull["strikes"][1]["ce"]["ai"]["iv"] < 0.40  # trading-day time convention vs calendar-day test prices
    late = opt.annotate_chain(_chain(), d, 0.5, 0.02, datetime(2026, 10, 24, 15, 5))
    assert late["available"] is False


@pytest.mark.parametrize("missing", ["spot", "expiry"])
def test_annotate_needs_inputs(missing):
    c = _chain()
    c[missing] = None
    assert opt.annotate_chain(c, opt.fit_dists(np.linspace(0, 1, 500), np.linspace(-1, 1, 500)), 0.5, 0.02, datetime(2026, 10, 24, 11)).get("available") is False



def test_options_api_eod_fallback(tmp_path):
    import io
    import zipfile

    import pandas as pd
    from fastapi.testclient import TestClient

    from backend.api import create_app

    rows = []
    for k in (90, 95, 100, 105, 110):
        for t in ("CE", "PE"):
            rows.append({"TckrSymb": "ABC", "FinInstrmTp": "STO", "XpryDt": "2026-10-27", "StrkPric": k, "OptnTp": t, "ClsPric": 3.0,
                         "PrvsClsgPric": 2.5, "OpnIntrst": 1000 + k, "ChngInOpnIntrst": 10, "TtlTradgVol": 5, "FinInstrmNm": f"ABC{k}{t}",
                         "UndrlygPric": 101.0, "NewBrdLotQty": 500})
    raw = tmp_path / "data/nse_fo/raw"
    raw.mkdir(parents=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", pd.DataFrame(rows).to_csv(index=False))
    (raw / "BhavCopy_NSE_FO_0_0_0_20261023_F_0000.csv.zip").write_bytes(buf.getvalue())
    c = TestClient(create_app(tmp_path, neo=None))
    d = c.get("/api/options/ABC").json()
    assert d["chain"]["source"] == "eod" and d["chain"]["spot"] == 101.0 and len(d["chain"]["strikes"]) == 5
    assert d["chain"]["lot_size"] == 500 and d["ai"]["available"] is False and d["chain"]["as_of"] == "2026-10-23"
    assert c.get("/api/options/NOPE").status_code == 404
    assert c.get("/api/options/A;B").status_code == 400
