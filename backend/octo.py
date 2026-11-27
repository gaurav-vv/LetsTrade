"""Octo AI: the chat assistant inside LetsTrade (text only, paper money only).

How it answers: the API puts a compact DATA block (your paper account, the AI's paper trades, live prices, tested
ranges and warnings, IPOs) in front of the question, so one model call per message is enough. The model must use
only those numbers. Providers are tried in order and the next one is used when a free limit (HTTP 429) or an error
hits: Gemini Flash -> Gemini Flash-Lite -> Groq GPT-OSS 120B -> Groq Llama 3.1 8B. Keys come from the environment
(GEMINI_API_KEY, GROQ_API_KEY); nothing personal (PAN, passwords, broker keys) is ever sent.
Octo can PROPOSE a paper order; the app shows a Confirm button and only then calls the normal paper order endpoint.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import date
from pathlib import Path

import httpx

log = logging.getLogger("marketmind")

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
PROVIDERS = [  # (name, kind, model); models can be overridden with OCTO_MODELS="gemini:gemini-flash-latest,groq:openai/gpt-oss-120b"
    # Flash-Lite first: answers in a few seconds (Flash often timed out from the server, 30 Oct 2026) and has the bigger free quota
    ("Gemini Flash-Lite", "gemini", "gemini-flash-lite-latest"),
    ("Gemini Flash", "gemini", "gemini-flash-latest"),
    ("Groq GPT-OSS 120B", "groq", "openai/gpt-oss-120b"),
    ("Groq Llama 3.1 8B", "groq", "llama-3.1-8b-instant"),
]
DAILY_HINT = {"gemini": 1250, "groq": 15000}  # rough published free requests/day (Flash + Flash-Lite; Groq 120B + 8B)
MAX_HISTORY = 10
MAX_MSG = 2000

SYSTEM = """You are Octo AI, the assistant inside LetsTrade, a personal app for Indian markets (NSE) used by a new trader.
Everything in the app is PAPER money: no real orders exist.

Rules:
- Reply in the user's language and style (English, Hindi or Hinglish). Be short, plain and friendly. Use short paragraphs or "- " bullets. No tables, no emoji.
- Use ONLY the facts and numbers in the DATA block and the APP MANUAL below. If something is in neither, say you don't have that data. Never invent prices, levels, news or forecasts.
- You know the whole app: for "how do I…", "what is…", "where is…" questions, explain using the manual and point to the exact screen (for example "Portfolio › Orders").
- Tested and trustworthy: the 80% likely ranges (next hour and to 15:15), the spike warning (info only), and the paper bots Overnight 5, Weekly strangle and Intraday strangle.
- NOT tested / practice only: any up/down "direction %" and the bots Top 8, Exam rule and Best option. Say so whenever you mention them.
- Never promise profit or say a trade will surely work. If there is no tested signal for a decision, say so and give the trade-offs (for example: book half, keep a stop).
- "Rs" amounts: write like ₹1,240. Times are IST.
- If, and only if, the user clearly asks you to place or exit a PAPER trade, end your reply with exactly one line:
  ACTION {"exit": "<position key from DATA>", "qty": <shares or units, optional>}      (to exit one of the user's open positions)
  ACTION {"kind": "equity", "side": "BUY" or "SELL", "symbol": "<NSE symbol>", "qty": <shares>, "product": "CNC" or "MIS"}   (new stock order)
  Use the exact key and symbol from DATA. Do not say the trade is done: the app asks the user to confirm it.
  You cannot place option or futures orders except exits of existing positions."""

_lock = threading.Lock()
KNOWLEDGE_PATH = Path(__file__).with_name("octo_knowledge.md")


APP_Q = re.compile(r"\b(app|how|kaise|kya hai|what is|where|kahan|screen|tab|button|bot|bots|strangle|overnight|top ?8|exam|range|spike|time machine|"
                   r"portfolio|order|limit|charges|ipo|gmp|octo|test|tested|learn|train|schedule|when|kab|setting|theme|journal|lab|radar|chain)\b", re.I)


def system_prompt(full: bool = True) -> str:
    """Rules + the full app manual (backend/octo_knowledge.md), re-read when the file changes."""
    if not full:
        return SYSTEM
    try:
        kb = KNOWLEDGE_PATH.read_text(encoding="utf-8")
    except OSError:
        kb = ""
    return SYSTEM + ("\n\nAPP MANUAL (how LetsTrade works; use it for any question about the app, its screens, bots, tests and schedule. "
                     "Live numbers in DATA override older numbers here):\n" + kb if kb else "")


_env_mtime = None


def _load_env() -> None:
    """Pick up keys added to .env without a restart (re-read only when the file changes)."""
    global _env_mtime
    p = Path(".env")
    try:
        m = p.stat().st_mtime
    except OSError:
        return
    if m != _env_mtime:
        from dotenv import dotenv_values

        for k, v in dotenv_values(p).items():
            if k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OCTO_MODELS") and v:
                os.environ[k] = v.strip()
        _env_mtime = m


def configured() -> dict:
    _load_env()
    return {"gemini": bool(os.environ.get("GEMINI_API_KEY")), "groq": bool(os.environ.get("GROQ_API_KEY"))}


def providers() -> list[tuple[str, str, str]]:
    env = os.environ.get("OCTO_MODELS")
    if env:
        out = []
        for part in env.split(","):
            kind, _, model = part.strip().partition(":")
            if kind in ("gemini", "groq") and model:
                out.append((f"{kind.title()} {model}", kind, model))
        if out:
            return out
    return PROVIDERS


# ------------------------------------------------------------------ usage counter (data/state/octo_usage.json)
def _usage_path(state: Path) -> Path:
    return Path(state) / "octo_usage.json"


def usage(state: Path) -> dict:
    try:
        u = json.loads(_usage_path(state).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        u = {}
    today = u.get(date.today().isoformat(), {})
    return {"date": date.today().isoformat(), "by_provider": today, "requests": sum(today.values()),
            "free_hint": sum(DAILY_HINT[k] for k, on in configured().items() if on)}


def _count(state: Path, name: str) -> None:
    with _lock:
        p = _usage_path(state)
        try:
            u = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            u = {}
        d = date.today().isoformat()
        u = {k: v for k, v in u.items() if k >= (date.fromordinal(date.today().toordinal() - 30)).isoformat()}
        u.setdefault(d, {})[name] = u.get(d, {}).get(name, 0) + 1
        p.write_text(json.dumps(u), encoding="utf-8")


# ------------------------------------------------------------------ model calls
class OctoUnavailable(RuntimeError):
    pass


def _gemini(model: str, system: str, msgs: list[dict], client: httpx.Client) -> str:
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["text"]}]} for m in msgs],
            "generationConfig": {"temperature": 0.4, "maxOutputTokens": 2048}}
    r = client.post(GEMINI_URL.format(model=model), headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, json=body)
    r.raise_for_status()
    c = (r.json().get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in (c.get("content") or {}).get("parts", []) if not p.get("thought"))
    if not text.strip():
        raise RuntimeError(f"empty reply ({c.get('finishReason')})")
    return text


def _groq(model: str, system: str, msgs: list[dict], client: httpx.Client) -> str:
    body = {"model": model, "temperature": 0.4, "max_tokens": 1500,
            "messages": [{"role": "system", "content": system}] + [{"role": m["role"], "content": m["text"]} for m in msgs]}
    r = client.post(GROQ_URL, headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"}, json=body)
    r.raise_for_status()
    text = ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    if not text.strip():
        raise RuntimeError("empty reply")
    return text


def ask(state: Path, data: str, history: list[dict], message: str, client: httpx.Client | None = None) -> dict:
    """One answer. history = [{"role": "user"|"assistant", "text": ...}] (oldest first). Tries each provider in turn."""
    on = configured()
    if not any(on.values()):
        raise OctoUnavailable("Octo AI needs a free key: add GEMINI_API_KEY (Google AI Studio) or GROQ_API_KEY (Groq) to the server's .env")
    msgs = [m for m in history[-MAX_HISTORY:] if m.get("role") in ("user", "assistant") and isinstance(m.get("text"), str)]
    msgs = [{"role": m["role"], "text": m["text"][:4000]} for m in msgs]
    # DATA goes with the newest question only (fresh numbers every time, older turns stay short)
    msgs.append({"role": "user", "text": f"DATA (live from the app):\n{data}\n\nQUESTION:\n{message[:MAX_MSG]}"})
    if msgs[0]["role"] != "user":
        msgs = msgs[1:]
    c = client or httpx.Client(timeout=httpx.Timeout(20, connect=8))
    errors = []
    system = system_prompt()
    system_short = system_prompt(full=bool(APP_Q.search(message)))  # Groq's free tier allows few tokens a minute
    for name, kind, model in providers():
        if not on.get(kind):
            continue
        try:
            text = (_gemini if kind == "gemini" else _groq)(model, system if kind == "gemini" else system_short, msgs, c)
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            errors.append(f"{name}: {'free limit reached' if code == 429 else f'HTTP {code}'}")
            log.warning("octo %s: HTTP %s %s", name, code, exc.response.text[:200])
            continue
        except Exception as exc:  # noqa: BLE001 - try the next provider
            errors.append(f"{name}: {type(exc).__name__}")
            log.warning("octo %s: %s", name, exc)
            continue
        _count(state, name)
        reply, action = split_action(text)
        return {"reply": reply, "action": action, "provider": name}
    raise OctoUnavailable("Octo AI could not answer right now (" + "; ".join(errors) + "). Try again in a minute.")


ACTION_RE = re.compile(r"^\s*ACTION\s*(\{.*\})\s*$", re.M)
AUDIO_TYPES = {"audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/wav", "audio/aac", "audio/x-m4a", "audio/3gpp"}
HEAR_PROMPT = ("Transcribe exactly what the speaker says. They talk to an assistant called Octo inside a stock-market app and may speak English, Hindi or Hinglish, "
               "with NSE stock names (RELIANCE, TCS, EPACK), NIFTY, BANKNIFTY, IPO, GMP, strangle. Write Hindi words in Roman letters "
               "(Hinglish), keep numbers as digits, and return only the words, nothing else. If there is no speech, return an empty line.")


def hear(state: Path, audio: bytes, mime: str, client: httpx.Client | None = None) -> dict:
    """Speech -> text with Gemini (the same free key). Returns {"text", "provider"}."""
    import base64

    if not configured().get("gemini"):
        raise OctoUnavailable("Voice needs the Gemini key in the server's .env")
    mime = mime.split(";")[0].strip().lower()
    if mime not in AUDIO_TYPES:
        raise ValueError("unsupported audio format")
    body = {"contents": [{"role": "user", "parts": [{"inline_data": {"mime_type": mime, "data": base64.b64encode(audio).decode()}},
                                                    {"text": HEAR_PROMPT}]}],
            "generationConfig": {"temperature": 0, "maxOutputTokens": 400}}
    c = client or httpx.Client(timeout=httpx.Timeout(25, connect=8))
    errors = []
    for name, kind, model in providers():
        if kind != "gemini":
            continue
        try:
            r = c.post(GEMINI_URL.format(model=model), headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, json=body)
            r.raise_for_status()
            cand = (r.json().get("candidates") or [{}])[0]
            text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought")).strip()
        except Exception as exc:  # noqa: BLE001 - try the next model
            errors.append(f"{name}: {getattr(getattr(exc, 'response', None), 'status_code', type(exc).__name__)}")
            log.warning("octo hear %s: %s", name, exc)
            continue
        _count(state, name)
        return {"text": text.strip().strip('"'), "provider": name}
    raise OctoUnavailable("Couldn't understand the audio right now (" + "; ".join(errors) + ")")


def split_action(text: str) -> tuple[str, dict | None]:
    """Remove the ACTION line from the reply and parse it (None if missing or not valid JSON)."""
    m = None
    for m in ACTION_RE.finditer(text):
        pass
    if not m:
        return text.strip(), None
    reply = (text[: m.start()] + text[m.end():]).strip()
    try:
        a = json.loads(m.group(1))
    except ValueError:
        return reply, None
    return reply, a if isinstance(a, dict) else None
