"""PIN login for when the dashboard is reachable from the internet (cloud server + phone app).

Off unless LT_PIN_HASH is set in .env, so the local PC setup is unchanged.
  - PIN stored only as a salted PBKDF2 hash:  uv run marketmind set-pin
  - Session: HMAC-signed cookie (HttpOnly, Secure on HTTPS, SameSite=Strict), 30 days
  - Brute force: 5 wrong PINs from one IP -> 15 min lock; 30 wrong overall in an hour -> global lock
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time

COOKIE = "lt_session"
SESSION_DAYS = 30
PUBLIC = ("/login", "/api/login", "/static/logo.svg", "/favicon.ico")
_ITER = 200_000
_fails: dict[str, list[float]] = {}
_lock = threading.Lock()


def hash_pin(pin: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    d = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, _ITER)
    return f"pbkdf2${_ITER}${base64.b64encode(salt).decode()}${base64.b64encode(d).decode()}"


def check_pin(pin: str, stored: str) -> bool:
    try:
        _, it, salt, dig = stored.split("$")
        d = hashlib.pbkdf2_hmac("sha256", pin.encode(), base64.b64decode(salt), int(it))
        return hmac.compare_digest(d, base64.b64decode(dig))
    except (ValueError, TypeError):
        return False


def enabled() -> bool:
    return bool(os.environ.get("LT_PIN_HASH"))


def _secret() -> bytes:
    # signing key: LT_SECRET if set, else derived from the PIN hash (changing the PIN logs everyone out)
    return (os.environ.get("LT_SECRET") or os.environ.get("LT_PIN_HASH", "")).encode()


def make_token(now: float | None = None) -> str:
    exp = int((now or time.time()) + SESSION_DAYS * 86400)
    body = f"{exp}.{secrets.token_hex(8)}"
    sig = hmac.new(_secret(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def valid_token(tok: str | None, now: float | None = None) -> bool:
    if not tok or tok.count(".") != 2:
        return False
    exp, nonce, sig = tok.split(".")
    good = hmac.new(_secret(), f"{exp}.{nonce}".encode(), hashlib.sha256).hexdigest()
    try:
        return hmac.compare_digest(sig, good) and int(exp) > (now or time.time())
    except ValueError:
        return False


def locked(ip: str, now: float | None = None) -> int:
    """Seconds left on a lock for this IP (or the global lock), 0 if free."""
    now = now or time.time()
    with _lock:
        mine = [t for t in _fails.get(ip, []) if now - t < 900]
        _fails[ip] = mine
        everyone = [t for v in _fails.values() for t in v if now - t < 3600]
    if len(mine) >= 5:
        return int(900 - (now - mine[-5]))
    if len(everyone) >= 30:
        return int(3600 - (now - sorted(everyone)[-30]))
    return 0


def record_fail(ip: str, now: float | None = None) -> None:
    with _lock:
        _fails.setdefault(ip, []).append(now or time.time())


def clear(ip: str) -> None:
    with _lock:
        _fails.pop(ip, None)


LOGIN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#f4f2ee" media="(prefers-color-scheme: light)"><meta name="theme-color" content="#000000" media="(prefers-color-scheme: dark)">
<title>LetsTrade · Sign in</title><link rel="icon" href="/static/logo.svg">
<style>
:root{--page:#f4f2ee;--card:#fff;--line:#e6e2da;--ink:#1b1d22;--muted:#6d7280;--field:#f6f4f0;--btn:#1b1d22;--btn-ink:#fff;--err:#e5484d;--sh:0 18px 50px rgba(30,30,50,.12)}
@media (prefers-color-scheme:dark){:root{--page:#000;--card:rgba(16,16,16,.8);--line:#222;--ink:#ededed;--muted:#8f8f8f;--field:#141414;--btn:#ededed;--btn-ink:#000;--err:#ff5c5c;--sh:0 24px 70px rgba(0,0,0,.7)}}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--page);color:var(--ink);-webkit-font-smoothing:antialiased}
form{width:min(360px,90vw);padding:34px 28px 28px;border-radius:32px;background:var(--card);border:1px solid var(--line);box-shadow:var(--sh);
backdrop-filter:blur(20px);text-align:center;animation:in .32s cubic-bezier(.16,1,.3,1) both}
@keyframes in{from{opacity:0;transform:translateY(10px) scale(.98)}to{opacity:1;transform:none}}
img{width:64px;height:64px;border-radius:50%}h1{margin:14px 0 4px;font-size:22px;letter-spacing:-.02em}p{margin:0 0 22px;color:var(--muted);font-size:14px}
input{width:100%;height:56px;border-radius:999px;border:1px solid var(--line);background:var(--field);color:var(--ink);
font-size:24px;letter-spacing:10px;text-align:center;outline:none;transition:border-color .2s,box-shadow .2s}input:focus{border-color:var(--muted);box-shadow:0 0 0 4px rgba(127,127,127,.15)}
button{margin-top:14px;width:100%;height:52px;border:0;border-radius:999px;font-size:16px;font-weight:700;color:var(--btn-ink);cursor:pointer;
background:var(--btn);transition:transform .12s,opacity .2s}button:active{transform:scale(.97)}button:disabled{opacity:.6}.err{color:var(--err);min-height:20px;margin:12px 0 0;font-size:14px}
.note{margin:14px 0 0;font-size:12px;color:var(--muted)}
</style></head><body>
<form id="f"><img src="/static/logo.svg" alt=""><h1>LetsTrade</h1><p>Enter your PIN</p>
<input id="pin" type="password" inputmode="numeric" autocomplete="current-password" minlength="4" maxlength="12" required autofocus aria-label="PIN">
<button id="b" type="submit">Unlock</button><div class="err" id="e" role="alert"></div><div class="note">Stays signed in for 30 days on this device</div></form>
<script src="/login.js"></script></body></html>"""

LOGIN_JS = """document.getElementById('f').addEventListener('submit',async(ev)=>{ev.preventDefault();const b=document.getElementById('b'),e=document.getElementById('e');
b.disabled=true;e.textContent='';try{const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json','X-MarketMind':'1'},
body:JSON.stringify({pin:document.getElementById('pin').value})});if(r.ok){location.replace('/');return}
const d=await r.json().catch(()=>({}));e.textContent=d.detail||'Wrong PIN';}catch{e.textContent='Cannot reach the server'}
b.disabled=false;document.getElementById('pin').select();});"""
