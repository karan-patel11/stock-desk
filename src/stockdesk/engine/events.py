"""Append-only run log (the blackboard).

Every surface renders from these events only. The schema follows the Roundtable contract
(claude/spaces-2026-12-14.md): 14 event types, six actors, strings up to 2,000 characters,
payloads up to 20 kB. Anything else is refused at write time, so a bad event never reaches a page.

Storage: SQLite in WAL mode (readers never block the writer). One writer lock per process.
Subscribers are woken through a Condition, so streaming has no polling delay.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .. import common
from ..common import ToolError

TYPES = (
    "run_started", "fetch_done", "model_call", "report", "verification", "question", "answer",
    "interjection", "paused", "resumed", "cap_hit", "verdict", "run_failed", "run_finished",
)
ACTORS = ("controller", "user", "chief", "fundamental", "technical", "news")
ANALYSTS = ("fundamental", "technical", "news")
ACTOR_ALIASES = {"sentiment": "news"}
TERMINAL = ("run_failed", "run_finished")
MAX_STRING = 2000
MAX_PAYLOAD = 20_000

# Required payload keys per type. Extra keys are allowed (they are additive for the page).
REQUIRED: dict[str, tuple[str, ...]] = {
    "run_started": ("ticker", "goal", "caps"),
    "fetch_done": ("connector", "status", "entries"),
    "model_call": ("step", "bundle", "purpose"),
    "report": ("text", "stance"),
    "verification": ("role", "round", "results"),
    "question": ("target", "question", "cites"),
    "answer": ("text", "cites"),
    "interjection": ("kind", "text"),
    "paused": ("reason",),
    "resumed": ("reason",),
    "cap_hit": ("cap", "value"),
    "verdict": ("headline", "horizons", "proofs", "flips", "disagreement", "citations", "advice_scan"),
    "run_failed": ("error",),
    "run_finished": ("calls", "tokens_in", "tokens_out", "cost_usd"),
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    ticker TEXT NOT NULL,
    goal TEXT NOT NULL,
    adapter TEXT,
    model TEXT,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts TEXT NOT NULL,
    type TEXT NOT NULL,
    actor TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE (run_id, seq)
);
CREATE INDEX IF NOT EXISTS events_run ON events (run_id, seq);
CREATE TABLE IF NOT EXISTS verdicts (
    run_id TEXT PRIMARY KEY,
    ticker TEXT NOT NULL,
    date TEXT NOT NULL,
    data_as_of TEXT,
    adapter TEXT,
    model TEXT,
    verdict TEXT NOT NULL
);
"""


def _check_strings(value: Any, where: str) -> None:
    if isinstance(value, str):
        if len(value) > MAX_STRING:
            raise ToolError("bad_output", f"{where}: string longer than {MAX_STRING} characters")
    elif isinstance(value, dict):
        for key, item in value.items():
            _check_strings(item, f"{where}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_strings(item, f"{where}[{index}]")


def validate(type_: str, actor: str, payload: dict[str, Any]) -> str:
    """Return the canonical actor or raise. Mirrors the page's fail-closed checks."""
    if type_ not in TYPES:
        raise ToolError("bad_output", f"unknown event type {type_!r}")
    actor = ACTOR_ALIASES.get(actor, actor)
    if actor not in ACTORS:
        raise ToolError("bad_output", f"unknown actor {actor!r}")
    if not isinstance(payload, dict):
        raise ToolError("bad_output", "payload must be an object")
    missing = [key for key in REQUIRED[type_] if key not in payload]
    if missing:
        raise ToolError("bad_output", f"{type_} payload is missing {', '.join(missing)}")
    _check_strings(payload, type_)
    if len(json.dumps(payload, separators=(",", ":"))) > MAX_PAYLOAD:
        raise ToolError("bad_output", f"{type_} payload is larger than {MAX_PAYLOAD} bytes")
    return actor


def db_path() -> Path:
    return common.home() / "stockdesk.db"


class EventLog:
    """Thread-safe append-only log. One instance per process (see shared())."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path or db_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._changed = threading.Condition()
        self._version = 0
        self._local = threading.local()
        with self._conn() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=True)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        yield conn

    # ---- runs ---------------------------------------------------------
    def create_run(self, run_id: str, ticker: str, goal: str, adapter: str | None, model: str | None) -> None:
        with self._lock, self._conn() as conn:
            conn.execute("INSERT INTO runs (run_id, ticker, goal, adapter, model, created) VALUES (?,?,?,?,?,?)",
                         (run_id, ticker, goal, adapter, model, common.utc_iso()))

    def run_info(self, run_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ---- events -------------------------------------------------------
    def append(self, run_id: str, type_: str, actor: str, payload: dict[str, Any]) -> dict[str, Any]:
        actor = validate(type_, actor, payload)
        body = json.dumps(payload, separators=(",", ":"), default=common.plain)
        with self._lock, self._conn() as conn:
            last = conn.execute("SELECT MAX(seq) FROM events WHERE run_id = ?", (run_id,)).fetchone()[0]
            if last is not None:
                closed = conn.execute("SELECT type FROM events WHERE run_id = ? AND seq = ?", (run_id, last)).fetchone()[0]
                if closed in TERMINAL:
                    raise ToolError("bad_input", f"run {run_id} is closed; no events after {closed}")
            seq = (last or 0) + 1
            ts = common.utc_iso()
            conn.execute("INSERT INTO events (run_id, seq, ts, type, actor, payload) VALUES (?,?,?,?,?,?)",
                         (run_id, seq, ts, type_, actor, body))
        with self._changed:
            self._version += 1
            self._changed.notify_all()
        return {"seq": seq, "run_id": run_id, "ts": ts, "type": type_, "actor": actor, "payload": payload}

    def events(self, run_id: str, after: int = 0) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT seq, run_id, ts, type, actor, payload FROM events "
                                "WHERE run_id = ? AND seq > ? ORDER BY seq", (run_id, after)).fetchall()
        return [{"seq": r["seq"], "run_id": r["run_id"], "ts": r["ts"], "type": r["type"],
                 "actor": r["actor"], "payload": json.loads(r["payload"])} for r in rows]

    def follow(self, run_id: str, after: int = 0, idle_timeout: float = 15.0,
               stop: threading.Event | None = None) -> Iterator[dict[str, Any] | None]:
        """Yield events as they arrive; yield None after idle_timeout with nothing new (a keep-alive tick).
        Ends after a terminal event."""
        last = after
        while not (stop and stop.is_set()):
            with self._changed:
                seen = self._version   # read before querying, so an append in between is never missed
            fresh = self.events(run_id, last)
            for event in fresh:
                last = event["seq"]
                yield event
                if event["type"] in TERMINAL:
                    return
            if not fresh:
                with self._changed:
                    woke = self._version != seen or self._changed.wait(timeout=idle_timeout)
                if not woke:
                    yield None

    # ---- verdict journal (FR-21) --------------------------------------
    def save_verdict(self, run_id: str, ticker: str, data_as_of: str | None, adapter: str | None,
                     model: str | None, verdict: dict[str, Any]) -> None:
        with self._lock, self._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO verdicts (run_id, ticker, date, data_as_of, adapter, model, verdict) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (run_id, ticker, common.utc_iso()[:10], data_as_of, adapter, model,
                          json.dumps(verdict, separators=(",", ":"))))

    def verdicts(self, ticker: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if ticker:
                rows = conn.execute("SELECT * FROM verdicts WHERE ticker = ? ORDER BY date DESC", (ticker,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM verdicts ORDER BY date DESC").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["verdict"] = json.loads(item["verdict"])
            out.append(item)
        return out

    # ---- purge (FR-23) -------------------------------------------------
    def purge(self, run_id: str | None = None) -> int:
        with self._lock, self._conn() as conn:
            if run_id:
                n = conn.execute("DELETE FROM events WHERE run_id = ?", (run_id,)).rowcount
                conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
                conn.execute("DELETE FROM verdicts WHERE run_id = ?", (run_id,))
            else:
                n = conn.execute("DELETE FROM events").rowcount
                conn.execute("DELETE FROM runs")
                conn.execute("DELETE FROM verdicts")
        return n


_shared: dict[str, EventLog] = {}
_shared_lock = threading.Lock()


def shared() -> EventLog:
    """One EventLog per database path in this process (the path follows STOCKDESK_HOME)."""
    path = str(db_path())
    with _shared_lock:
        if path not in _shared:
            _shared[path] = EventLog(Path(path))
        return _shared[path]
