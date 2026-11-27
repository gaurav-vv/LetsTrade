import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.api import create_app


@pytest.fixture
def client(tmp_path):
    (tmp_path / "progress.yaml").write_text(
        "milestones:\n  - {id: M1, name: Engine, status: done, tasks: [{name: a, status: done}]}\n", encoding="utf-8"
    )
    run = tmp_path / "runs" / "demo_20260101-000000_abcd1234"
    run.mkdir(parents=True)
    summary = {
        "run_name": "demo", "generated_at": "2026-01-01T00:00:00", "strategy": {"name": "ema_trend", "params": {}},
        "segments": {"out_of_sample": {"equity": {"cagr": 0.1}, "trades": {"trades": 5, "expectancy_pct": 0.01}}},
    }
    (run / "run.json").write_text(json.dumps(summary), encoding="utf-8")
    pd.DataFrame({"trading_date": ["2024-01-01"], "equity": [100.0], "benchmark": [float("nan")]}).to_csv(
        run / "equity.csv", index=False)
    pd.DataFrame({"symbol": ["AAA"], "net_pnl": [5.0]}).to_csv(run / "trades.csv", index=False)
    (tmp_path / "runs" / "not_a_run").mkdir()  # no run.json -> ignored
    return TestClient(create_app(tmp_path, "runs"))


def test_index_and_static(client):
    r = client.get("/")
    assert r.status_code == 200 and "LetsTrade" in r.text
    assert client.get("/static/logo.svg").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_progress(client):
    assert client.get("/api/progress").json()["milestones"][0]["id"] == "M1"


def test_runs_list_and_detail(client):
    runs = client.get("/api/runs").json()
    assert [r["id"] for r in runs] == ["demo_20260101-000000_abcd1234"]
    assert runs[0]["oos_cagr"] == 0.1
    d = client.get(f"/api/runs/{runs[0]['id']}").json()
    assert d["trades"][0]["symbol"] == "AAA"
    assert d["equity"][0]["benchmark"] is None  # NaN made JSON-safe
    assert d["fills"] == []  # missing file -> empty


def test_rejects_bad_run_ids(client):
    assert client.get("/api/runs/not_a_run").status_code == 404
    assert client.get("/api/runs/..%5C..%5Cetc").status_code in (400, 404)
    assert client.get("/api/runs/a b").status_code == 400
