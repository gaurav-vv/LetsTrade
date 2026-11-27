from fastapi.testclient import TestClient

from backend.api import create_app, describe_action


def test_describe_split_bonus_and_unmatched():
    two = describe_action({"ex_date": "2024-10-28", "action": "adjust", "ratio_from": 1.0, "ratio_to": 0.5, "source": "derived:price_gap_2x"})
    assert two["detected"] and "2 shares for every 1" in two["title"] and "1:1 bonus" in two["title"]
    ten = describe_action({"ex_date": "2022-07-28", "action": "split", "ratio_from": 1.0, "ratio_to": 0.1, "source": "nse"})
    assert not ten["detected"] and "10-for-1 split" in ten["title"]
    bonus = describe_action({"ex_date": "2020-01-01", "action": "bonus", "ratio_from": 3.0, "ratio_to": 2.0, "source": "nse"})
    assert bonus["title"].startswith("Bonus 1:2")
    odd = describe_action({"ex_date": "2023-03-02", "action": "adjust", "ratio_from": 1.0, "ratio_to": 0.276, "source": "derived:open_gap_unmatched"})
    assert odd["title"].startswith("Price adjustment") and "demerger" in odd["detail"]


def test_events_endpoint_without_config(tmp_path):
    c = TestClient(create_app(tmp_path, neo=None))
    assert c.get("/api/intraday").status_code == 404
    (tmp_path / "data" / "state").mkdir(parents=True)
    (tmp_path / "data" / "state" / "intraday.json").write_text('{"counts": {}, "results": []}', encoding="utf-8")
    assert c.get("/api/intraday").json()["results"] == []
    assert c.get("/api/stocks/RELIANCE/events").json() == {"symbol": "RELIANCE", "events": []}
    assert c.get("/api/stocks/A;B/events").status_code == 400
