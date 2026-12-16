"""Append-only run log (the blackboard) and the engine's SQLite store.

Every surface renders from these events only. The contract is docs/contracts/EVENTS.md: 14 event types, six actors,
strings up to 2,000 characters, payloads up to 20 kB (UTF-8 bytes), extra payload keys allowed, `ms` optional on any
payload. Anything else is refused at write time (ToolError bad_output), so a bad event never reaches a page.

Storage: <home>/stockdesk.db, SQLite in WAL mode (readers never block the writer). Each append is one
BEGIN IMMEDIATE transaction, so writers in several threads or processes never collide on seq and never write after a
run's terminal event. Followers in this process are woken through a Condition (no polling delay); followers in
another process see new rows within one poll interval.

Tables: runs, events, verdicts (the run store) and alerts, theories, graph_nodes, graph_links, exposures, scorecard
(filled from B7/B8). PRAGMA user_version is the schema version; a newer database is refused, never rewritten.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .. import common
from ..common import ToolError

SCHEMA_VERSION = 1
TYPES = (
    "run_started", "fetch_done", "model_call", "report", "verification", "question", "answer",
    "interjection", "paused", "resumed", "cap_hit", "verdict", "run_failed", "run_finished",
)
ACTORS = ("controller", "user", "chief", "fundamental", "technical", "news")
ANALYSTS = ("fundamental", "technical", "news")
ROLES = ("chief",) + ANALYSTS
ACTOR_ALIASES = {"sentiment": "news"}
TERMINAL = ("run_failed", "run_finished")
MAX_STRING = 2000
MAX_PAYLOAD = 20_000
DISCLAIMER = "Research only, not financial advice."

# Who may write each type (EVENTS.md, "actor" column).
WRITERS: dict[str, tuple[str, ...]] = {
    "run_started": ("controller",), "fetch_done": ("controller",), "model_call": ROLES,
    "report": ANALYSTS, "verification": ("controller",), "question": ("chief",), "answer": ROLES,
    "interjection": ("user",), "paused": ("controller",), "resumed": ("controller",), "cap_hit": ("controller",),
    "verdict": ("chief",), "run_failed": ("controller",), "run_finished": ("controller",),
}
# Required payload keys per type. With OPTIONAL these are the only keys a payload may carry (DECISIONS A17).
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
    "verdict": ("headline", "horizons", "proofs", "flips", "disagreement", "citations", "advice_scan", "disclaimer"),
    "run_failed": ("error",),
    "run_finished": ("calls", "tokens_in", "tokens_out", "cost_usd"),
}
OPTIONAL: dict[str, tuple[str, ...]] = {
    "run_started": ("as_of", "adapter", "model"),
    "fetch_done": ("detail",),
    "model_call": ("tokens_in", "tokens_out"),
    "report": ("claims",),
    "verification": ("crosschecks", "unsupported_shift"),
    "question": (),
    "answer": ("corrects", "redirect", "stance"),
    "interjection": ("target", "command", "routed_to", "note", "user_evidence"),
    "paused": ("retry_after_s",),
    "resumed": ("retry_after_s",),
    "cap_hit": (),
    "verdict": ("not_enough_evidence",),
    "run_failed": ("detail",),
    "run_finished": ("ms_total", "ms_by_step"),
}
ANY_PAYLOAD = ("ms",)   # optional on every type
# The keys nested objects may carry (EVENTS.md lists them; nothing else is accepted).
ENTRY_KEYS = ("id", "fact", "value", "unit", "period", "source", "source_tier", "locator", "url", "derived_from",
              "available_at")
CLAIM_KEYS = ("type", "text", "value", "unit", "family", "period", "cite")
RESULT_KEYS = ("cite", "claim", "status", "reason", "code")
CROSSCHECK_KEYS = ("news_cite", "filing", "move", "note")
MOVE_KEYS = ("z", "label")
HORIZON_KEYS = ("direction", "confidence", "why")
FLIP_KEYS = ("kind", "text", "ref")
CITATION_KEYS = ("verified", "total", "corrected")
ADVICE_SCAN_KEYS = ("checked", "matches")
GOALS = ("short", "medium", "long", "all")
HORIZONS = ("short", "medium", "long")
CAP_KEYS = ("calls", "core", "repair", "verdict_retry", "rounds", "human")
FETCH_STATUS = ("ok", "no_data", "failed", "partial")   # partial: the fetch budget ended first (B5)
STEPS = ("round1", "repair", "round2", "verdict", "human")
ROUNDS = (1, 2, "human")
ANALYST_STANCES = ("bullish", "bearish", "neutral", "no_data")
NEWS_STANCES = ("positive", "negative", "neutral", "insufficient_coverage")
RESULT_STATUS = ("PASS", "FAIL")
INTERJECTION_KINDS = ("question", "command")
COMMANDS = ("pause", "resume", "verdict_now", "kill")
PAUSE_REASONS = ("user", "rate_limited")
CAPS_HIT = ("calls", "repair", "rounds", "human", "tokens")
DIRECTIONS = ("bullish", "bearish", "neutral")
CONFIDENCE = ("low", "medium", "high")
FLIP_KINDS = ("metric_threshold", "indicator_state", "event", "narrative")
FILING_CHECK = ("found", "none")
_EID = re.compile(r"^E\d+$")
_CODE = re.compile(r"^[a-z][a-z0-9_]*$")

# Store tables beyond the run log (DESK_API.md, SCENARIOS_AND_THEORIES.md).
ALERT_KINDS = ("filing", "move", "gate", "stake", "deal", "linked", "theory", "drift", "review")
ALERT_SEVERITY = ("high", "mid", "low")
LINK_TYPES = ("owns", "listed_as", "earns_from", "sells_to", "depends_on", "competes_with", "co_moves_with",
              "member_of", "sensitive_to", "exposed_to", "located_in", "led_by")
LINK_STATUS = ("approved", "measured", "user_claim", "unsourced")
THEORY_STATUS = ("open", "hit", "miss", "unclear")
THEORY_DIRECTIONS = ("up", "down", "unclear")


def _in(values: tuple[Any, ...]) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


_SCHEMA = f"""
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
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    seq INTEGER NOT NULL CHECK (seq > 0),
    ts TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN {_in(TYPES)}),
    actor TEXT NOT NULL CHECK (actor IN {_in(ACTORS)}),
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
CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    ticker TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN {_in(ALERT_KINDS)}),
    sev TEXT NOT NULL CHECK (sev IN {_in(ALERT_SEVERITY)}),
    text TEXT NOT NULL CHECK (length(text) > 0),
    run TEXT NOT NULL,
    sources TEXT NOT NULL CHECK (json_array_length(sources) > 0),
    chain TEXT,
    read INTEGER NOT NULL DEFAULT 0 CHECK (read IN (0, 1))
);
CREATE INDEX IF NOT EXISTS alerts_ts ON alerts (ts);
CREATE TABLE IF NOT EXISTS theories (
    id TEXT PRIMARY KEY,
    holding TEXT NOT NULL,
    run TEXT NOT NULL,
    trigger TEXT NOT NULL CHECK (json_array_length(trigger) > 0),
    chain_type TEXT NOT NULL,
    chain TEXT NOT NULL,
    effects TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN {_in(THEORY_DIRECTIONS)}),
    impact TEXT NOT NULL,
    watch TEXT NOT NULL,
    window_days INTEGER NOT NULL CHECK (window_days > 0),
    status TEXT NOT NULL CHECK (status IN {_in(THEORY_STATUS)}),
    opened TEXT NOT NULL,
    closed TEXT
);
CREATE TABLE IF NOT EXISTS graph_nodes (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    grp TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS graph_links (
    id TEXT PRIMARY KEY,
    src TEXT NOT NULL REFERENCES graph_nodes (id),
    dst TEXT NOT NULL REFERENCES graph_nodes (id),
    type TEXT NOT NULL CHECK (type IN {_in(LINK_TYPES)}),
    status TEXT NOT NULL CHECK (status IN {_in(LINK_STATUS)}),
    source TEXT,
    locator TEXT,
    as_of TEXT,
    available_at TEXT,
    expires TEXT,
    strength_value REAL,
    strength_unit TEXT,
    CHECK (src <> dst),
    CHECK (status = 'unsourced' OR status = 'user_claim' OR source IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS graph_links_src ON graph_links (src);
CREATE INDEX IF NOT EXISTS graph_links_dst ON graph_links (dst);
CREATE TABLE IF NOT EXISTS exposures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    factor TEXT NOT NULL,
    region TEXT,
    direction_words TEXT,
    quote TEXT NOT NULL CHECK (length(quote) > 0),
    filing TEXT NOT NULL,
    locator TEXT,
    as_of TEXT,
    available_at TEXT,
    factors_version TEXT NOT NULL,
    UNIQUE (ticker, factor, region, filing)
);
CREATE TABLE IF NOT EXISTS scorecard (
    chain_type TEXT PRIMARY KEY,
    hits INTEGER NOT NULL CHECK (hits >= 0),
    total INTEGER NOT NULL CHECK (total >= 0),
    updated TEXT NOT NULL,
    CHECK (hits <= total)
);
"""


# --------------------------------------------------------------------------
# Validation (mirrors the page's fail-closed checks; extra keys allowed)
# --------------------------------------------------------------------------

def _bad(message: str) -> ToolError:
    return ToolError("bad_output", message)


def _check_strings(value: Any, where: str) -> None:
    if isinstance(value, str):
        if len(value) > MAX_STRING:
            raise _bad(f"{where}: string longer than {MAX_STRING} characters")
    elif isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise _bad(f"{where}: keys must be strings")
            _check_strings(item, f"{where}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_strings(item, f"{where}[{index}]")


def _text(p: dict[str, Any], key: str, where: str, *, optional: bool = False) -> None:
    if optional and p.get(key) is None:
        return
    value = p.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _bad(f"{where}.{key} must be a non-empty string")


def _one_of(p: dict[str, Any], key: str, allowed: tuple[Any, ...], where: str, *, optional: bool = False) -> None:
    if optional and key not in p:
        return
    value = p.get(key)
    if isinstance(value, bool) or value not in allowed:
        raise _bad(f"{where}.{key} must be one of {'|'.join(map(str, allowed))}, got {value!r}")


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _eids(value: Any, where: str, *, exactly: int | None = None) -> None:
    if not isinstance(value, list) or not all(isinstance(i, str) and _EID.match(i) for i in value):
        raise _bad(f"{where} must be a list of evidence IDs like E12")
    if exactly is not None and (len(value) != exactly or len(set(value)) != exactly):
        raise _bad(f"{where} must hold exactly {exactly} distinct evidence IDs")


def _keys(value: dict[str, Any], allowed: tuple[str, ...], where: str) -> None:
    extra = sorted(set(value) - set(allowed))
    if extra:
        raise _bad(f"{where} has keys outside the contract: {', '.join(extra)} (allowed: {', '.join(allowed)})")


def fetch_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """An evidence entry projected onto the keys fetch_done allows (drops run, tool, retrieved_at)."""
    return {key: entry[key] for key in ENTRY_KEYS if key in entry}


def _stance(value: Any, actor: str, where: str) -> None:
    allowed = NEWS_STANCES if actor == "news" else ANALYST_STANCES
    if not isinstance(value, dict) or set(value) != set(HORIZONS):
        raise _bad(f"{where} must have exactly short, medium and long")
    for h in HORIZONS:
        if value[h] not in allowed:
            raise _bad(f"{where}.{h} must be one of {'|'.join(allowed)}")


def _objects(value: Any, where: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(i, dict) for i in value):
        raise _bad(f"{where} must be a list of objects")
    return value


def _check_payload(type_: str, actor: str, p: dict[str, Any]) -> None:
    w = type_
    if "ms" in p and not _number(p["ms"]):
        raise _bad(f"{w}.ms must be a non-negative number")
    if type_ == "run_started":
        _text(p, "ticker", w)
        _one_of(p, "goal", GOALS, w)
        caps = p["caps"]
        if not isinstance(caps, dict) or set(caps) != set(CAP_KEYS) or not all(_count(caps[k]) for k in CAP_KEYS):
            raise _bad(f"{w}.caps must have exactly {', '.join(CAP_KEYS)} as non-negative integers")
        for key in ("as_of", "adapter", "model"):
            _text(p, key, w, optional=True)
    elif type_ == "fetch_done":
        _text(p, "connector", w)
        _one_of(p, "status", FETCH_STATUS, w)
        for i, entry in enumerate(_objects(p["entries"], f"{w}.entries")):
            _keys(entry, ENTRY_KEYS, f"{w}.entries[{i}]")
            if not isinstance(entry.get("id"), str) or not _EID.match(entry["id"]):
                raise _bad(f"{w}.entries[{i}].id must be an evidence ID")
            _text(entry, "fact", f"{w}.entries[{i}]")
            if entry.get("source_tier") is not None and entry["source_tier"] not in common.SOURCE_TIERS:
                raise _bad(f"{w}.entries[{i}].source_tier is not a known tier")
            if entry.get("derived_from") is not None:
                _eids(entry["derived_from"], f"{w}.entries[{i}].derived_from")
        _text(p, "detail", w, optional=True)
    elif type_ == "model_call":
        _one_of(p, "step", STEPS, w)
        _eids(p["bundle"], f"{w}.bundle")
        _text(p, "purpose", w)
        for key in ("tokens_in", "tokens_out"):
            if p.get(key) is not None and not _count(p[key]):
                raise _bad(f"{w}.{key} must be a non-negative integer or null")
    elif type_ == "report":
        _text(p, "text", w)
        _stance(p["stance"], actor, f"{w}.stance")
        if "claims" in p:
            from . import trust   # the claim schema lives with the verifier
            trust.validate_claims(p["claims"])
            for i, claim in enumerate(p["claims"]):
                _keys(claim, CLAIM_KEYS, f"{w}.claims[{i}]")
    elif type_ == "verification":
        _one_of(p, "role", ROLES, w)
        _one_of(p, "round", ROUNDS, w)
        from .trust import FAILURE_REASONS   # the failure codes live with the verifier
        for i, r in enumerate(_objects(p["results"], f"{w}.results")):
            _keys(r, RESULT_KEYS, f"{w}.results[{i}]")
            _one_of(r, "status", RESULT_STATUS, f"{w}.results[{i}]")
            if not isinstance(r.get("cite", ""), str) or not isinstance(r.get("reason", ""), str):
                raise _bad(f"{w}.results[{i}]: cite and reason must be strings")
            if r["status"] == "FAIL":
                code = str(r.get("reason", "")).split(":", 1)[0]
                if code not in FAILURE_REASONS or r.get("code", code) != code:
                    raise _bad(f"{w}.results[{i}]: a FAIL reason must start with a failure code "
                               f"({', '.join(FAILURE_REASONS)}), and code must match it")
        if "crosschecks" in p:
            for i, c in enumerate(_objects(p["crosschecks"], f"{w}.crosschecks")):
                _keys(c, CROSSCHECK_KEYS, f"{w}.crosschecks[{i}]")
                if isinstance(c.get("move"), dict):
                    _keys(c["move"], MOVE_KEYS, f"{w}.crosschecks[{i}].move")
                _one_of(c, "filing", FILING_CHECK, f"{w}.crosschecks[{i}]")
        if "unsupported_shift" in p and not isinstance(p["unsupported_shift"], bool):
            raise _bad(f"{w}.unsupported_shift must be true or false")
    elif type_ == "question":
        _one_of(p, "target", ANALYSTS, w)
        _text(p, "question", w)
        _eids(p["cites"], f"{w}.cites")
    elif type_ == "answer":
        _text(p, "text", w)
        _eids(p["cites"], f"{w}.cites")
        if p.get("corrects") is not None and not (isinstance(p["corrects"], str) and _EID.match(p["corrects"])):
            raise _bad(f"{w}.corrects must be an evidence ID")
        _one_of(p, "redirect", ANALYSTS, w, optional=True)
        if "stance" in p:
            _stance(p["stance"], actor, f"{w}.stance")
    elif type_ == "interjection":
        _one_of(p, "kind", INTERJECTION_KINDS, w)
        _text(p, "text", w)
        _one_of(p, "target", ROLES, w, optional=True)
        _one_of(p, "routed_to", ROLES, w, optional=True)
        _one_of(p, "command", COMMANDS, w, optional=(p.get("kind") != "command"))
        if "note" in p and not isinstance(p["note"], bool):
            raise _bad(f"{w}.note must be true or false")
        if "user_evidence" in p:
            _eids(p["user_evidence"], f"{w}.user_evidence")
    elif type_ in ("paused", "resumed"):
        _one_of(p, "reason", PAUSE_REASONS, w)
        if p.get("retry_after_s") is not None and not _number(p["retry_after_s"]):
            raise _bad(f"{w}.retry_after_s must be a non-negative number")
    elif type_ == "cap_hit":
        _one_of(p, "cap", CAPS_HIT, w)
        if not _number(p["value"]):
            raise _bad(f"{w}.value must be a non-negative number")
    elif type_ == "verdict":
        _check_verdict(p)
    elif type_ == "run_failed":
        if not isinstance(p["error"], str) or not _CODE.match(p["error"]):
            raise _bad(f"{w}.error must be a typed error code like rate_limited")
        _text(p, "detail", w, optional=True)
    elif type_ == "run_finished":
        for key in ("calls", "tokens_in", "tokens_out"):
            if p[key] is not None and not _count(p[key]):
                raise _bad(f"{w}.{key} must be a non-negative integer or null")
        if p["cost_usd"] is not None and not _number(p["cost_usd"]):
            raise _bad(f"{w}.cost_usd must be a non-negative number or null")
        if p.get("ms_total") is not None and not _number(p["ms_total"]):
            raise _bad(f"{w}.ms_total must be a non-negative number")
        if "ms_by_step" in p and (not isinstance(p["ms_by_step"], dict)
                                  or not all(_number(v) for v in p["ms_by_step"].values())):
            raise _bad(f"{w}.ms_by_step must map steps to non-negative numbers")


def _check_verdict(p: dict[str, Any]) -> None:
    w = "verdict"
    from .. import verify
    _text(p, "headline", w)
    horizons = p["horizons"]
    if not isinstance(horizons, dict) or set(horizons) != set(HORIZONS):
        raise _bad(f"{w}.horizons must have exactly short, medium and long")
    not_enough = p.get("not_enough_evidence", False)
    if not isinstance(not_enough, bool):
        raise _bad(f"{w}.not_enough_evidence must be true or false")
    prose = [p["headline"], str(p.get("disagreement", ""))]
    for h in HORIZONS:
        item = horizons[h]
        if not isinstance(item, dict):
            raise _bad(f"{w}.horizons.{h} must be an object")
        _keys(item, HORIZON_KEYS, f"{w}.horizons.{h}")
        _one_of(item, "direction", DIRECTIONS, f"{w}.horizons.{h}")
        _text(item, "why", f"{w}.horizons.{h}")
        confidence = item.get("confidence")
        if not_enough:
            if confidence is not None:
                raise _bad(f"{w}.horizons.{h}.confidence must be null when not_enough_evidence")
        elif confidence not in CONFIDENCE:
            raise _bad(f"{w}.horizons.{h}.confidence must be low|medium|high (null only with not_enough_evidence)")
        prose.append(item["why"])
    _eids(p["proofs"], f"{w}.proofs", exactly=3)
    for i, flip in enumerate(_objects(p["flips"], f"{w}.flips")):
        _keys(flip, FLIP_KEYS, f"{w}.flips[{i}]")
        _one_of(flip, "kind", FLIP_KINDS, f"{w}.flips[{i}]")
        _text(flip, "text", f"{w}.flips[{i}]")
        prose.append(flip["text"])
    if not isinstance(p["disagreement"], str):
        raise _bad(f"{w}.disagreement must be a string")
    c = p["citations"]
    if isinstance(c, dict):
        _keys(c, CITATION_KEYS, f"{w}.citations")
    if (not isinstance(c, dict) or not all(_count(c.get(k)) for k in ("verified", "total", "corrected"))
            or c["verified"] > c["total"]):
        raise _bad(f"{w}.citations must be {{verified, total, corrected}} counts with verified <= total")
    # Rule 3: research, not advice. The disclaimer is required, the controller's scan must have run clean, and the
    # user-facing prose is scanned again here.
    if not isinstance(p["disclaimer"], str) or DISCLAIMER not in p["disclaimer"]:
        raise _bad(f"{w}.disclaimer must say {DISCLAIMER!r}")
    scan = p["advice_scan"]
    if (not isinstance(scan, dict) or not isinstance(scan.get("checked"), bool)
            or not isinstance(scan.get("matches"), list)):
        raise _bad(f"{w}.advice_scan must be {{checked: bool, matches: []}}")
    _keys(scan, ADVICE_SCAN_KEYS, f"{w}.advice_scan")
    if not scan["checked"] or scan["matches"]:
        raise _bad(f"{w}.advice_scan must be checked with no matches")
    advice = verify.advice_matches("\n".join(prose))
    if advice:
        raise _bad(f"{w} contains advice wording: {', '.join(sorted({m['phrase'] for m in advice}))}")


def encode(payload: Any) -> str:
    """The stored form: compact JSON, UTF-8, no NaN or infinity (the page could not parse them)."""
    try:
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False, default=common.plain)
    except ToolError as exc:
        raise _bad(f"payload: {exc.detail}") from None
    except (TypeError, ValueError) as exc:
        raise _bad(f"payload is not plain JSON: {exc}") from None


def validate(type_: str, actor: str, payload: dict[str, Any]) -> str:
    """Return the canonical actor or raise bad_output."""
    if type_ not in TYPES:
        raise _bad(f"unknown event type {type_!r}")
    actor = ACTOR_ALIASES.get(actor, actor)
    if actor not in ACTORS:
        raise _bad(f"unknown actor {actor!r}")
    if actor not in WRITERS[type_]:
        raise _bad(f"{actor} may not write {type_} (allowed: {', '.join(WRITERS[type_])})")
    if not isinstance(payload, dict):
        raise _bad("payload must be an object")
    missing = [key for key in REQUIRED[type_] if key not in payload]
    if missing:
        raise _bad(f"{type_} payload is missing {', '.join(missing)}")
    _keys(payload, REQUIRED[type_] + OPTIONAL[type_] + ANY_PAYLOAD, f"{type_} payload")
    _check_strings(payload, type_)
    _check_payload(type_, actor, payload)
    if len(encode(payload).encode("utf-8")) > MAX_PAYLOAD:
        raise _bad(f"{type_} payload is larger than {MAX_PAYLOAD} bytes")
    return actor


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

def db_path() -> Path:
    return common.home() / "stockdesk.db"


class EventLog:
    """Thread-safe, process-safe append-only log. One instance per database per process (see shared())."""

    def __init__(self, path: Path | None = None, poll_s: float = 0.05):
        self.path = Path(path or db_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.poll_s = poll_s
        self._lock = threading.Lock()
        self._changed = threading.Condition()
        self._version = 0
        self._local = threading.local()
        with self._conn() as conn:
            found = conn.execute("PRAGMA user_version").fetchone()[0]
            if found > SCHEMA_VERSION:
                raise ToolError("bad_input", f"{self.path} has schema {found}, newer than this DOJI ({SCHEMA_VERSION});"
                                             " update DOJI instead of opening it")
            conn.executescript(_SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=True)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        yield conn

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One BEGIN IMMEDIATE transaction: the write lock is taken before anything is read, across processes."""
        with self._lock, self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        with self._changed:
            self._version += 1
            self._changed.notify_all()

    def close(self) -> None:
        """Close this thread's connection (server threads call it when they end)."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    # ---- runs ---------------------------------------------------------
    def create_run(self, run_id: str, ticker: str, goal: str, adapter: str | None, model: str | None) -> None:
        if not common.RUN_RE.match(run_id or ""):
            raise ToolError("bad_input", f"invalid run id {run_id!r}")
        if goal not in GOALS:
            raise ToolError("bad_input", f"goal must be one of {'|'.join(GOALS)}")
        try:
            with self._write() as conn:
                conn.execute("INSERT INTO runs (run_id, ticker, goal, adapter, model, created) VALUES (?,?,?,?,?,?)",
                             (run_id, common.normalize_ticker(ticker), goal, adapter, model, common.utc_iso()))
        except sqlite3.IntegrityError:
            raise ToolError("bad_input", f"run {run_id} already exists") from None

    def start_run(self, run_id: str, ticker: str, goal: str, caps: dict[str, int], *, adapter: str | None = None,
                  model: str | None = None, as_of: str | None = None) -> dict[str, Any]:
        """create_run plus the run_started event (CONTEXT section 5: written before the API replies)."""
        payload: dict[str, Any] = {"ticker": common.normalize_ticker(ticker), "goal": goal, "caps": caps}
        payload.update({k: v for k, v in (("as_of", as_of), ("adapter", adapter), ("model", model)) if v})
        validate("run_started", "controller", payload)   # before the run row exists, so a bad start leaves nothing
        self.create_run(run_id, ticker, goal, adapter, model)
        return self.append(run_id, "run_started", "controller", payload)

    def run_info(self, run_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY created DESC, run_id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def open_runs(self) -> list[str]:
        """Runs with no terminal event: the ones a restart resumes."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT r.run_id FROM runs r WHERE NOT EXISTS (SELECT 1 FROM events e WHERE e.run_id = r.run_id "
                f"AND e.type IN {_in(TERMINAL)}) ORDER BY r.run_id").fetchall()
        return [r[0] for r in rows]

    # ---- events -------------------------------------------------------
    def append(self, run_id: str, type_: str, actor: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.append_many(run_id, [(type_, actor, payload)])[0]

    def append_many(self, run_id: str, items: list[tuple[str, str, dict[str, Any]]]) -> list[dict[str, Any]]:
        """Append several events in one transaction: all of them or none (a connector's fetch_done chunks, so a
        crash never leaves half a result in the log)."""
        rows = [(type_, validate(type_, actor, payload), encode(payload)) for type_, actor, payload in items]
        out = []
        with self._write() as conn:
            if conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is None:
                raise ToolError("bad_input", f"run {run_id} not found")
            last = conn.execute("SELECT seq, type FROM events WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
                                (run_id,)).fetchone()
            seq, last_type = (last["seq"], last["type"]) if last else (0, None)
            for type_, actor, body in rows:
                if last_type is None and type_ != "run_started":
                    raise ToolError("bad_input", f"run {run_id}: the first event must be run_started")
                if last_type is not None:
                    if last_type in TERMINAL:
                        raise ToolError("bad_input", f"run {run_id} is closed; no events after {last_type}")
                    if type_ == "run_started":
                        raise ToolError("bad_input", f"run {run_id} has already started")
                seq += 1
                ts = common.utc_iso()
                conn.execute("INSERT INTO events (run_id, seq, ts, type, actor, payload) VALUES (?,?,?,?,?,?)",
                             (run_id, seq, ts, type_, actor, body))
                last_type = type_
                # What readers get: the stored payload, so a replay is byte-identical to the live stream.
                out.append({"seq": seq, "run_id": run_id, "ts": ts, "type": type_, "actor": actor,
                            "payload": json.loads(body)})
        return out

    def events(self, run_id: str, after: int = 0) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT seq, run_id, ts, type, actor, payload FROM events "
                                "WHERE run_id = ? AND seq > ? ORDER BY seq", (run_id, after)).fetchall()
        return [{"seq": r["seq"], "run_id": r["run_id"], "ts": r["ts"], "type": r["type"],
                 "actor": r["actor"], "payload": json.loads(r["payload"])} for r in rows]

    def follow(self, run_id: str, after: int = 0, idle_timeout: float = 15.0,
               stop: threading.Event | None = None) -> Iterator[dict[str, Any] | None]:
        """Yield events as they arrive; yield None after idle_timeout with nothing new (a keep-alive tick).
        Ends after a terminal event. Writers in this process wake it at once; rows written by another process are
        seen within poll_s."""
        last = after
        idle_since = time.monotonic()
        while not (stop and stop.is_set()):
            with self._changed:
                seen = self._version   # read before querying, so an append in between is never missed
            fresh = self.events(run_id, last)
            for event in fresh:
                last = event["seq"]
                yield event
                if event["type"] in TERMINAL:
                    return
            if fresh:
                idle_since = time.monotonic()
                continue
            remaining = idle_timeout - (time.monotonic() - idle_since)
            if remaining <= 0:
                idle_since = time.monotonic()
                yield None
                continue
            with self._changed:
                if self._version == seen:
                    self._changed.wait(timeout=min(self.poll_s, remaining))

    # ---- verdict journal (FR-21) --------------------------------------
    def save_verdict(self, run_id: str, ticker: str, data_as_of: str | None, adapter: str | None,
                     model: str | None, verdict: dict[str, Any]) -> None:
        with self._write() as conn:
            conn.execute("INSERT OR REPLACE INTO verdicts (run_id, ticker, date, data_as_of, adapter, model, verdict) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (run_id, ticker, common.utc_iso()[:10], data_as_of, adapter, model, encode(verdict)))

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

    # ---- alerts (DESK_API.md; written by the watch engine in B7) --------
    def add_alert(self, alert_id: str, ticker: str, kind: str, sev: str, text: str, run: str, sources: list[str],
                  chain: list[Any] | None = None) -> dict[str, Any]:
        """Every alert has sources (CONTEXT section 12): at least one evidence ID of `run`."""
        _eids(sources, "alert sources")
        if not sources:
            raise _bad("an alert needs at least one source")
        for eid in sources:
            if common.read_evidence(run, eid) is None:
                raise _bad(f"alert source {eid} is not in run {run}")
        try:
            with self._write() as conn:
                conn.execute("INSERT INTO alerts (id, ts, ticker, kind, sev, text, run, sources, chain) "
                             "VALUES (?,?,?,?,?,?,?,?,?)",
                             (alert_id, common.utc_iso(), ticker, kind, sev, text, run, encode(sources),
                              encode(chain) if chain is not None else None))
        except sqlite3.IntegrityError as exc:
            raise _bad(f"alert refused: {exc}") from None
        return self.alerts(alert_id=alert_id)[0]

    def alerts(self, since: str | None = None, alert_id: str | None = None) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM alerts", []
        if alert_id:
            sql, args = sql + " WHERE id = ?", [alert_id]
        elif since:
            sql, args = sql + " WHERE ts > ?", [since]
        with self._conn() as conn:
            rows = conn.execute(sql + " ORDER BY ts, id", args).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["sources"] = json.loads(item["sources"])
            item["chain"] = json.loads(item["chain"]) if item["chain"] else []
            item["read"] = bool(item["read"])
            out.append(item)
        return out

    def mark_alert_read(self, alert_id: str) -> bool:
        with self._write() as conn:
            return conn.execute("UPDATE alerts SET read = 1 WHERE id = ?", (alert_id,)).rowcount == 1

    # ---- purge (FR-23) -------------------------------------------------
    def purge(self, run_id: str | None = None) -> int:
        """purge(run_id) (`--run`): that run's events, run row and verdict only. purge() (`--all`): every table in
        the store, including alerts, theories, the graph, exposures and the scorecard. Returns events deleted."""
        with self._write() as conn:
            if run_id:
                n = conn.execute("DELETE FROM events WHERE run_id = ?", (run_id,)).rowcount
                conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
                conn.execute("DELETE FROM verdicts WHERE run_id = ?", (run_id,))
            else:
                n = conn.execute("DELETE FROM events").rowcount
                for table in ("graph_links", "graph_nodes", "runs", "verdicts", "alerts", "theories", "exposures",
                              "scorecard"):
                    conn.execute(f"DELETE FROM {table}")   # links before nodes (foreign key)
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
