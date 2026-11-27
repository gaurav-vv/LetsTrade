import numpy as np
import pandas as pd

from backend.intraday import features, model


def _candles(seed: int, days: int = 80, drift: float = 0.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    frames, px = [], 100.0
    for dt in pd.bdate_range("2025-01-01", periods=days):
        t = pd.date_range(f"{dt.date()} 09:15", f"{dt.date()} 15:25", freq="5min")
        c = px * np.exp(np.cumsum(rng.normal(drift, 0.002, len(t))))
        o = np.r_[px * (1 + rng.normal(0, 0.003)), c[:-1]]
        frames.append(pd.DataFrame({"t": t, "open": o, "high": np.maximum(o, c) * 1.0005, "low": np.minimum(o, c) * 0.9995,
                                    "close": c, "volume": rng.integers(1000, 9000, len(t)).astype(float)}))
        px = c[-1]
    return pd.concat(frames, ignore_index=True)


def test_no_lookahead_features_ignore_the_future(tmp_path):
    """Changing every candle AFTER a decision time must not change that decision's features."""
    data = {"NIFTY": _candles(0), "AAA": _candles(1), "BBB": _candles(2)}
    full = features.build(data, tmp_path, label=False)
    day = full["date"].unique()[50]
    cut = pd.Timestamp(day) + pd.Timedelta(hours=11, minutes=10)  # decision 11:40 candle start -> closes 11:45
    tampered = {}
    for k, df in data.items():
        df = df.copy()
        fut = df["t"] > cut
        df.loc[fut, ["open", "high", "low", "close"]] *= 1.5  # a huge rally later that day and after
        df.loc[fut, "volume"] *= 9
        tampered[k] = df
    tam = features.build(tampered, tmp_path, label=False)
    cols = features.feature_columns(full)
    a = full[(full["date"] == day) & (full["hm"] <= 1110)].set_index(["symbol", "hm"])[cols]
    b = tam[(tam["date"] == day) & (tam["hm"] <= 1110)].set_index(["symbol", "hm"])[cols]
    assert len(a) == 2 * 4  # 9:40, 10:10, 10:40, 11:10 candles
    pd.testing.assert_frame_equal(a.sort_index(), b.sort_index(), check_exact=False, rtol=1e-9)


def test_label_uses_next_open_and_1515_close(tmp_path):
    data = {"NIFTY": _candles(0, 30), "AAA": _candles(1, 30)}
    X = features.build(data, tmp_path)
    df = data["AAA"]
    r = X.iloc[100]
    day = df[df["t"].dt.normalize() == r["date"]].reset_index(drop=True)
    i = int(np.where(day["t"].dt.hour * 100 + day["t"].dt.minute == r["hm"])[0][0])
    assert r["entry"] == day["open"][i + 1]
    assert r["exit"] == day.loc[day["t"].dt.strftime("%H%M") == "1510", "close"].iloc[0]


def test_model_on_noise_keeps_gate_closed(tmp_path):
    data = {"NIFTY": _candles(0, 160)} | {f"S{i}": _candles(10 + i, 160) for i in range(8)}
    X = features.build(data, tmp_path)
    bundle, rep = model.train(X)
    assert rep["test"]["auc"] < 0.6
    assert rep["gate"]["open"] is False and rep["gate"]["reasons"]
    sc = model.score(bundle, X.head(50))
    assert ((sc >= 0) & (sc <= 1)).all()



def test_radar_replay_and_api(tmp_path):
    import json

    from fastapi.testclient import TestClient

    from backend.api import create_app
    from backend.intraday import radar

    data = {"NIFTY": _candles(0, 160)} | {f"S{i}": _candles(10 + i, 160) for i in range(6)}
    cdir = tmp_path / "data/intraday/5min"
    cdir.mkdir(parents=True)
    for k, v in data.items():
        v.to_parquet(cdir / f"{k}.parquet", index=False)
    (tmp_path / "data/nse").mkdir(parents=True)
    pd.DataFrame({"symbol": [f"S{i}" for i in range(6)], "name": "x", "lot": 100}).to_csv(tmp_path / "data/nse/fo_stocks.csv", index=False)
    X = features.build(data, tmp_path)
    bundle, rep = model.train(X)
    st = tmp_path / "data/state"
    model.save(bundle, st / "fo_model/model.pkl")
    (st / "fo_model.json").write_text(json.dumps(rep, default=str), encoding="utf-8")
    snap = radar.snapshot(tmp_path, st, neo=None)
    assert snap["mode"] == "replay" and snap["times"] and len(snap["by_time"][snap["times"][0]]) == 6
    c = snap["by_time"][snap["times"][0]][0]
    assert 0 <= c["score"] <= 1 and "outcome" in c and c["plan"]["stop"] < c["price"]
    app = TestClient(create_app(tmp_path, neo=None))
    d = app.get("/api/fo-radar").json()
    assert d["model"]["gate"]["open"] is False and d["radar"] is None
    assert app.post("/api/fo-radar/refresh").status_code == 403  # needs the write header
    r = app.post("/api/fo-radar/refresh", headers={"X-MarketMind": "1"}).json()
    assert r["radar"]["mode"] == "replay"
