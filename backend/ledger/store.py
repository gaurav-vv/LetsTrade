"""Local SQLite store: immutable prediction ledger, outcomes, decisions, trade journal.

Predictions and outcomes are INSERT-only (database triggers reject UPDATE/DELETE),
so the track record can't be quietly edited after the fact. Each prediction id is a
hash of its content. Journal rows (your real trades) can be deleted to fix typos.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from backend.core.hashing import hash_obj

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('live', 'replay')),
    decision_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('signal', 'watch')),
    model_version TEXT NOT NULL,
    model_trained_until TEXT,
    config_hash TEXT,
    horizon_days INTEGER NOT NULL,
    predicted_event TEXT NOT NULL,
    probability REAL,
    threshold REAL,
    regime TEXT,
    last_close REAL,
    stop REAL,
    target REAL,
    qty INTEGER,
    risk_rupees REAL,
    est_round_trip_cost_pct REAL,
    fired TEXT,
    explanation TEXT,
    UNIQUE (mode, decision_date, symbol)
);
CREATE TRIGGER IF NOT EXISTS predictions_no_update BEFORE UPDATE ON predictions
BEGIN SELECT RAISE(ABORT, 'predictions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS predictions_no_delete BEFORE DELETE ON predictions
BEGIN SELECT RAISE(ABORT, 'predictions are immutable'); END;

CREATE TABLE IF NOT EXISTS outcomes (
    prediction_id TEXT PRIMARY KEY REFERENCES predictions(id),
    scored_at TEXT NOT NULL,
    entry_date TEXT, entry_price REAL, exit_date TEXT, exit_price REAL,
    exit_reason TEXT, net_return REAL, hit INTEGER
);
CREATE TRIGGER IF NOT EXISTS outcomes_no_update BEFORE UPDATE ON outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are immutable'); END;
CREATE TRIGGER IF NOT EXISTS outcomes_no_delete BEFORE DELETE ON outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are immutable'); END;

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prediction_id TEXT NOT NULL REFERENCES predictions(id),
    decided_at TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('taken', 'skipped')),
    reason TEXT
);

CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    trade_date TEXT NOT NULL,
    price REAL NOT NULL CHECK (price > 0),
    qty INTEGER NOT NULL CHECK (qty > 0),
    fees REAL NOT NULL DEFAULT 0 CHECK (fees >= 0),
    prediction_id TEXT REFERENCES predictions(id),
    reason TEXT,
    notes TEXT
);
CREATE INDEX IF NOT EXISTS ix_pred_date ON predictions(decision_date);
CREATE INDEX IF NOT EXISTS ix_pred_symbol ON predictions(symbol);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Ledger:
    def __init__(self, path: str | Path = "data/state/ledger.db"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------ predictions
    def add_predictions(self, rows: list[dict]) -> int:
        """Insert predictions; existing (mode, date, symbol) rows are left untouched. Returns # inserted."""
        inserted = 0
        with self._conn() as c:
            for r in rows:
                rec = dict(r)
                rec["fired"] = json.dumps(rec.get("fired", []))
                rec["explanation"] = json.dumps(rec.get("explanation", {}))
                rec.setdefault("created_at", _now())
                rec["id"] = hash_obj({k: rec[k] for k in ("mode", "decision_date", "symbol", "kind", "model_version",
                                                         "probability", "config_hash")})[:20]
                cols = ",".join(rec)
                ph = ",".join("?" for _ in rec)
                cur = c.execute(f"INSERT OR IGNORE INTO predictions ({cols}) VALUES ({ph})", list(rec.values()))
                inserted += cur.rowcount
        return inserted

    def predictions(self, mode: str | None = None, kind: str | None = None, symbol: str | None = None,
                    limit: int | None = None) -> list[dict]:
        q = ("SELECT p.*, o.entry_date, o.entry_price, o.exit_date, o.exit_price, o.exit_reason, o.net_return, o.hit, "
             "(SELECT action FROM decisions d WHERE d.prediction_id = p.id ORDER BY d.id DESC LIMIT 1) AS decision "
             "FROM predictions p LEFT JOIN outcomes o ON o.prediction_id = p.id WHERE 1=1")
        args: list = []
        for col, val in (("p.mode", mode), ("p.kind", kind), ("p.symbol", symbol)):
            if val:
                q += f" AND {col} = ?"
                args.append(val)
        q += " ORDER BY p.decision_date DESC, p.probability DESC"
        if limit:
            q += " LIMIT ?"
            args.append(int(limit))
        with self._conn() as c:
            rows = [dict(r) for r in c.execute(q, args)]
        for r in rows:
            r["fired"] = json.loads(r["fired"] or "[]")
            r["explanation"] = json.loads(r["explanation"] or "{}")
        return rows

    def get_prediction(self, pid: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM predictions WHERE id = ?", (pid,)).fetchone()
        return dict(r) if r else None

    def unscored(self) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT p.id, p.symbol, p.decision_date, p.horizon_days FROM predictions p "
                "LEFT JOIN outcomes o ON o.prediction_id = p.id WHERE o.prediction_id IS NULL")]

    def add_outcomes(self, rows: list[dict]) -> int:
        n = 0
        with self._conn() as c:
            for r in rows:
                cur = c.execute(
                    "INSERT OR IGNORE INTO outcomes (prediction_id, scored_at, entry_date, entry_price, exit_date, "
                    "exit_price, exit_reason, net_return, hit) VALUES (?,?,?,?,?,?,?,?,?)",
                    (r["prediction_id"], _now(), r.get("entry_date"), r.get("entry_price"), r.get("exit_date"),
                     r.get("exit_price"), r.get("exit_reason"), r.get("net_return"), r.get("hit")))
                n += cur.rowcount
        return n

    def has_mode_date(self, mode: str, decision_date: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM predictions WHERE mode=? AND decision_date=? LIMIT 1",
                             (mode, decision_date)).fetchone() is not None

    def mode_dates(self, mode: str) -> set[str]:
        with self._conn() as c:
            return {r[0] for r in c.execute("SELECT DISTINCT decision_date FROM predictions WHERE mode=?", (mode,))}

    # -------------------------------------------------------------- decisions
    def add_decision(self, prediction_id: str, action: str, reason: str = "") -> dict:
        if action not in ("taken", "skipped"):
            raise ValueError("action must be 'taken' or 'skipped'")
        if not self.get_prediction(prediction_id):
            raise KeyError("prediction not found")
        with self._conn() as c:
            cur = c.execute("INSERT INTO decisions (prediction_id, decided_at, action, reason) VALUES (?,?,?,?)",
                            (prediction_id, _now(), action, reason[:500]))
            return {"id": cur.lastrowid, "prediction_id": prediction_id, "action": action}

    # ---------------------------------------------------------------- journal
    def add_journal(self, entry: dict) -> dict:
        side = str(entry.get("side", "")).lower()
        if side not in ("buy", "sell"):
            raise ValueError("side must be buy or sell")
        symbol = str(entry.get("symbol", "")).strip().upper()
        if not symbol or len(symbol) > 30:
            raise ValueError("invalid symbol")
        price, qty = float(entry["price"]), int(entry["qty"])
        fees = float(entry.get("fees") or 0)
        if price <= 0 or qty <= 0 or fees < 0:
            raise ValueError("price and qty must be > 0, fees >= 0")
        trade_date = datetime.fromisoformat(str(entry["trade_date"])).date().isoformat()
        pid = entry.get("prediction_id") or None
        if pid and not self.get_prediction(pid):
            raise KeyError("linked prediction not found")
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO journal (created_at, symbol, side, trade_date, price, qty, fees, prediction_id, reason, notes)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (_now(), symbol, side, trade_date, price, qty, fees, pid,
                 str(entry.get("reason") or "")[:500], str(entry.get("notes") or "")[:2000]))
            return {"id": cur.lastrowid}

    def journal(self) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM journal ORDER BY trade_date DESC, id DESC")]

    def delete_journal(self, jid: int) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM journal WHERE id = ?", (int(jid),)).rowcount > 0
