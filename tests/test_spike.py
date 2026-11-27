import numpy as np
import pandas as pd

from backend.intraday import spike


def _idx(base):
    t = pd.concat([pd.Series(pd.date_range(f"{d} 09:15", f"{d} 15:25", freq="5min")) for d in pd.bdate_range("2026-10-19", periods=5).date])
    px = base * (1 + np.cumsum(np.random.default_rng(1).normal(0, 0.0005, len(t))))
    return pd.DataFrame({"t": t.to_numpy(), "open": px, "high": px * 1.0005, "low": px * 0.9995, "close": px, "volume": 0})


class _M:
    def predict_proba(self, A):
        return np.column_stack([1 - np.full(len(A), 0.4), np.full(len(A), 0.4)])


class _Iso:
    def predict(self, x):
        return np.asarray(x)


def test_feature_row_and_shrunk_score():
    c = {"NIFTY": _idx(22600), "BANKNIFTY": _idx(54000)}
    X = spike.feature_row(c, "NIFTY", 0.12, 12.0, 0.01, 1)
    need = ["r5", "r15", "z5", "z15", "dist_twap", "orb_pos", "o_r15", "rel_o_r15", "t_min", "iv", "dte", "expiry_day", "vix_prev"]
    assert len(X) == 1 and all(k in X for k in need) and X["t_min"].iloc[0] == 15 * 60 + 25 - 555
    ms = {lab: {"model": _M(), "calibrator": _Iso(), "features": need, "base_test": 0.10} for lab in ("long", "short")}
    s = spike.score(ms, X)
    assert s["call"]["p"] == round(0.10 + 0.30 * spike.OVERCONFIDENCE, 4) and s["put"]["normal"] == 0.10


def test_forecast_cone(tmp_path):
    import pickle

    zq = {h: [-1.3, -0.7, 0.0, 0.7, 1.3] for h in range(1, 7)}
    (tmp_path / "cone_NIFTY.pkl").write_bytes(pickle.dumps({"zq": zq, "coverage": {h: {"80": 0.79} for h in range(1, 7)}}))
    c = _idx(22600)
    X = pd.DataFrame({"sig5": [0.001]})
    f = spike.forecast(c, X, tmp_path, "NIFTY")
    k = f["cone"]
    assert len(k) == 6 and k[0]["p10"] < k[0]["p50"] == round(f["spot"], 2) < k[0]["p90"]
    assert (k[5]["p90"] - k[5]["p10"]) > (k[0]["p90"] - k[0]["p10"])  # widens with time
    assert f["past"][-1]["c"] == round(f["spot"], 2) and f["coverage80"] == 0.79


def test_premium_cone_per_leg(tmp_path):
    import pickle
    from datetime import datetime

    zq = {h: [-1.3, -0.7, 0.0, 0.7, 1.3] for h in range(1, 7)}
    (tmp_path / "cone_NIFTY.pkl").write_bytes(pickle.dumps({"zq": zq, "coverage": {}}))
    chain = {"spot": 22600, "strikes": [{"strike": 22600, "ce": {"ltp": 120.0}, "pe": {"ltp": 110.0}}, {"strike": 23500, "ce": {"ltp": 0.2}, "pe": None}]}
    n = spike.premium_cone(chain, {"spot": 22600}, 0.0012, tmp_path, "NIFTY", datetime(2026, 10, 28, 11, 0), 1)
    ce, pe = chain["strikes"][0]["ce"]["fc"], chain["strikes"][0]["pe"]["fc"]
    assert n == 2 and "fc" not in chain["strikes"][1]["ce"]
    assert ce["30"][0] < 120 < ce["30"][1] and pe["30"][0] < 110 < pe["30"][1]
    assert ce["30"][1] - ce["30"][0] > ce["15"][1] - ce["15"][0]  # wider over 30 min
