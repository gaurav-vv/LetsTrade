from fastapi.testclient import TestClient

from backend.api import auth, create_app

H = {"X-MarketMind": "1"}


def test_pin_hash_and_token(monkeypatch):
    h = auth.hash_pin("2468")
    assert auth.check_pin("2468", h) and not auth.check_pin("1357", h) and "2468" not in h
    monkeypatch.setenv("LT_PIN_HASH", h)
    t = auth.make_token(now=1000)
    assert auth.valid_token(t, now=2000) and not auth.valid_token(t, now=1000 + 31 * 86400)
    assert not auth.valid_token(t[:-1] + ("0" if t[-1] != "0" else "1"), now=2000)


def test_login_required_and_lockout(tmp_path, monkeypatch):
    monkeypatch.setenv("LT_PIN_HASH", auth.hash_pin("2468"))
    monkeypatch.setattr(auth, "_fails", {})
    monkeypatch.setattr("time.sleep", lambda s: None)
    c = TestClient(create_app(tmp_path, "runs", neo=None))
    assert c.get("/api/status").status_code == 401
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/login").status_code == 200
    assert c.post("/api/login", json={"pin": "1111"}, headers=H).status_code == 401
    assert c.post("/api/login", json={"pin": "2468"}, headers=H).status_code == 200
    assert c.get("/api/status").json()["auth"] is True
    c.cookies.clear()
    for _ in range(5):
        c.post("/api/login", json={"pin": "0000"}, headers=H)
    assert c.post("/api/login", json={"pin": "2468"}, headers=H).status_code == 429  # locked even with the right PIN


def test_no_pin_means_open(tmp_path, monkeypatch):
    monkeypatch.delenv("LT_PIN_HASH", raising=False)
    c = TestClient(create_app(tmp_path, "runs", neo=None))
    assert c.get("/api/status").status_code == 200
