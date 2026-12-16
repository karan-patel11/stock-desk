"""The run controller (BUILD_PLAN B5; CONTEXT section 5). Plain code: it is the only path between the agents, decides
every step, cap, check and confidence, and writes every event. Models only write text, which code validates.

    created -> fetching -> round1 -> verify1 -> round2 -> verify2 -> verdict -> done
    side states: paused_user, paused_rate_limited, failed, aborted

Fetch: the connectors run in parallel for at most the fetch budget (connectors.FETCH_BUDGET_S). One still running is
reported "partial" and keeps filling the cache in the background, sealed off from the run; the run never waits for it.
The run's as-of time (the look-ahead guard) is when the fetch phase ended: the last fetch_done event's time.

Budget (ASSUMED, A4): 14 calls = 8 core (3 reports, 1 question call, up to 3 answers, 1 verdict) + a shared pool of 5
repairs (at most one per analyst per step) + 1 verdict retry. People's questions use their own pool of 3. Two rounds.
A token cap per call. Repair slots in a parallel step go to units in a fixed order, so a run is reproducible.

The event log is the state. Every model reply is recorded (evidence/<run>/calls.jsonl, redacted) before its
model_call event, so:
  resume   re-runs the run's code against its own log: logged events are matched, not rewritten; recorded replies are
           reused, never asked again; work after the last logged event continues live.
  replay   builds a new run from a finished one: the same evidence ledger and fetch_done events, the recorded replies,
           and the original order of events (a turnstile), with no network. canonical_stream() of the two runs is
           byte-identical: everything but seq, run_id, ts and durations.

Commands (pause, resume, verdict_now, ask) are handled at step boundaries; kill is immediate. A rate limit pauses the
run; a wait of at most 2 minutes resumes on its own, once per run; a longer one waits for the user's resume.
Evidence fetched more than 24 h before the verdict is stale: the run fails closed (ASSUMED, A30).
"""
from __future__ import annotations

import json
import queue
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .. import common, verify
from ..common import ToolError
from . import adapters, confidence, connectors, events, prompts, trust

CAPS = {"calls": 14, "core": 8, "repair": 5, "verdict_retry": 1, "rounds": 2, "human": 3}
MAX_TOKENS = {"round1": 1500, "repair": 1500, "round2": 1000, "verdict": 1200, "human": 800}
CALL_TIMEOUT_S = 180
AUTO_RESUME_MAX_S = 120          # CONTEXT section 5: auto-resume once if the wait is under 2 minutes
STALE_AFTER_S = 24 * 3600        # CONTEXT section 5: data fetched more than 24 h earlier is stale
NEAR_FILING_DAYS = 3             # ASSUMED: a filing "near" a news date is within 3 calendar days (covers a weekend)
LANES = {"fundamental": ("fund", "filings", "deals"), "technical": ("tech", "move", "precedent"), "news": ("news",)}
ANALYSTS = events.ANALYSTS
NO_DATA = {"fundamental": "no_data", "technical": "no_data", "news": "insufficient_coverage"}
CALLS_FILE = "calls.jsonl"
FETCH_FILE = "fetch.json"
VERDICT_FAILED = "Verdict could not be produced; evidence table attached."


class Killed(Exception):
    """The user killed the run (its terminal events are already written)."""


class Divergence(Exception):
    """Resume or replay produced an event the log does not have where it should."""


class RunFailed(Exception):
    def __init__(self, error: str, detail: str):
        super().__init__(f"{error}: {detail}")
        self.error, self.detail = error, detail


# --------------------------------------------------------------------------
# Canonical events (what replay compares) and the journal (the turnstile)
# --------------------------------------------------------------------------

def canonical(type_: str, actor: str, payload: dict[str, Any]) -> str:
    stored = json.loads(events.encode(payload))
    stored.pop("ms", None)
    if type_ == "run_finished":
        stored.pop("ms_total", None)
        stored.pop("ms_by_step", None)
    actor = events.ACTOR_ALIASES.get(actor, actor)
    return json.dumps([type_, actor, stored], sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def canonical_stream(evts: list[dict[str, Any]]) -> bytes:
    """A run's events without seq, run_id, ts and durations: equal for a run and its replay, byte for byte."""
    return "\n".join(canonical(e["type"], e["actor"], e["payload"]) for e in evts).encode("utf-8")


class Journal:
    """Every event of a run goes through here. With `expected` events (resume: the run's own log after the fetch
    phase; replay: the original run's), an append waits until it is the next expected event, so parallel steps
    reproduce the logged order. Resume returns the logged event without writing it; replay writes it. Past the end
    of `expected`, appends go straight to the log."""

    def __init__(self, log: events.EventLog, run: str, expected: list[dict[str, Any]] | None = None, *,
                 write_expected: bool = False, wait_s: float = 60.0):
        self.log, self.run = log, run
        self.expected = list(expected or [])
        self.keys = [canonical(e["type"], e["actor"], e["payload"]) for e in self.expected]
        self.cursor = 0
        self.write_expected = write_expected
        self.wait_s = wait_s
        self.cond = threading.Condition()

    def peek(self) -> dict[str, Any] | None:
        with self.cond:
            return self.expected[self.cursor] if self.cursor < len(self.expected) else None

    @property
    def catching_up(self) -> bool:
        return self.peek() is not None

    def append(self, type_: str, actor: str, payload: dict[str, Any]) -> dict[str, Any]:
        key = canonical(type_, actor, payload)
        with self.cond:
            deadline = time.monotonic() + self.wait_s
            while self.cursor < len(self.expected):
                if self.keys[self.cursor] == key:
                    event = self.expected[self.cursor]
                    if self.write_expected:
                        event = self.log.append(self.run, type_, actor, payload)
                    self.cursor += 1
                    self.cond.notify_all()
                    return event
                left = deadline - time.monotonic()
                if left <= 0:
                    head = self.expected[self.cursor]
                    raise Divergence(f"the log has {head['type']} from {head['actor']} next (seq {head['seq']}); "
                                     f"this run produced {type_} from {actor}")
                self.cond.wait(left)
        return self.log.append(self.run, type_, actor, payload)


class Calls:
    """Recorded model replies, evidence/<run>/calls.jsonl: one JSON line per reply or error, written (fsync) before
    the model_call event that ends the call. `source` (replay) serves another run's records and re-records them."""

    def __init__(self, run: str, source: list[dict[str, Any]] | None = None):
        self.path = common.evidence_root() / run / CALLS_FILE
        self.lock = threading.Lock()
        self.pending: dict[str, list[dict[str, Any]]] = {}
        for record in (self.read(run) if source is None else source):
            self.pending.setdefault(record["id"], []).append(record)
        self.rewrite = source is not None

    @staticmethod
    def read(run: str) -> list[dict[str, Any]]:
        path = common.evidence_root() / run / CALLS_FILE
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _write(self, record: dict[str, Any]) -> None:
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            import os
            os.fsync(handle.fileno())

    def take(self, call_id: str) -> dict[str, Any] | None:
        with self.lock:
            queue_ = self.pending.get(call_id)
            if not queue_:
                return None
            record = queue_.pop(0)
            if self.rewrite:
                self._write(record)
            return record

    def put(self, record: dict[str, Any]) -> None:
        with self.lock:
            self._write(record)


def _parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _cites(claim: dict[str, Any]) -> list[str]:
    return list(claim["cite"]) if isinstance(claim["cite"], list) else [claim["cite"]]


def shown(claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Claims people may see: never one with advice wording (its FAIL stays in the verification event)."""
    return [c for c in claims if not verify.advice_matches(c["text"])]


WITHHELD = "Withheld by Jev: every claim used advice wording"


def render(claims: list[dict[str, Any]]) -> str:
    """The prose people read is rendered by code from the claims (CONTEXT section 5, step 3)."""
    return "\n".join(f"• {c['text']}" for c in claims)


def render_card(run: str, ticker: str, verdict: dict[str, Any]) -> str:
    """The verdict card as plain text (CLI). Confidence comes from code; the disclaimer is always the last line."""
    lines = [f"DOJI · {ticker} · {run}", verdict["headline"], ""]
    for h in events.HORIZONS:
        item = verdict["horizons"][h]
        label = item["confidence"] or "not enough evidence"
        lines.append(f"{h.capitalize():<7}{item['direction']:<9}{label:<20}{item['why']}")
    lines += ["", "Proofs: " + ", ".join(verdict["proofs"]), "What would change it:"]
    lines += [f"  - {f['text']}" + (f" [{f['ref']}]" if f.get("ref") else "") for f in verdict["flips"]]
    c = verdict["citations"]
    lines += [f"Disagreement: {verdict['disagreement']}",
              f"Citations: {c['verified']} of {c['total']} verified, {c['corrected']} corrected", "",
              verdict["disclaimer"]]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# The controller
# --------------------------------------------------------------------------

class Controller:
    def __init__(self, log: events.EventLog, run: str, adapter: Any, *, journal: Journal, calls: Calls,
                 replaying: bool = False, as_of: str | None = None, fetch_ts: str | None = None,
                 budget_s: float = connectors.FETCH_BUDGET_S, sleep: Callable[[float], None] = time.sleep,
                 check_stale: bool = True, connector_names: tuple[str, ...] | list[str] = connectors.DEFAULT,
                 workers: int = 3):
        started = log.events(run)[:1]
        if not started or started[0]["type"] != "run_started":
            raise ToolError("bad_input", f"run {run} has no run_started event")
        p = started[0]["payload"]
        self.log, self.run, self.adapter = log, run, adapter
        self.ticker, self.goal = p["ticker"], p["goal"]
        self.adapter_id, self.model = p.get("adapter"), p.get("model")
        self.user_as_of = p.get("as_of")
        self.headline = trust.headline_horizon(self.goal)
        self.journal, self.calls, self.replaying = journal, calls, replaying
        self.forced_as_of, self.forced_fetch_ts = as_of, fetch_ts
        self.budget_s, self._sleep_fn, self.check_stale = budget_s, sleep, check_stale
        self.connector_names = tuple(connector_names)
        self.workers = workers

        self.lock = threading.RLock()
        self.used = {"core": 0, "repair": 0, "verdict_retry": 0, "human": 0}
        self.cap_reported: set[str] = set()
        self.n_calls = 0
        self.tokens_in: int | None = 0
        self.tokens_out: int | None = 0
        self.costs: list[float | None] = []
        self.ms_by_step: dict[str, float] = {}

        self.fetch: dict[str, dict[str, Any]] = {}
        self.as_of = ""
        self.fetch_ts = ""
        self.lane_ids: dict[str, list[str]] = {}
        self.reports: dict[str, dict[str, Any]] = {}
        self.stance: dict[str, dict[str, str]] = {}
        self.crosschecks: list[dict[str, Any]] = []
        self.crosscheck_notes: list[str] = []
        self.answers: list[dict[str, Any]] = []
        self.background: list[threading.Thread] = []

        self.commands: queue.Queue[dict[str, Any]] = queue.Queue()
        self.killed = threading.Event()
        self.user_resume = threading.Event()
        self.rate_lock = threading.Lock()
        self.paused = False
        self.rate_paused = False
        self.auto_resumed = False
        self.verified_once = False
        self.verdict_pending = False
        self.skip_to_verdict = False
        self.result: dict[str, Any] = {}

    # ---- construction ---------------------------------------------------
    @classmethod
    def start(cls, ticker: str, goal: str, adapter_id: str, model: str, *, log: events.EventLog | None = None,
              adapter: Any = None, as_of: str | None = None,
              validate: Callable[[str], Any] | None = None, **kwargs: Any) -> "Controller":
        """Validate the ticker (SEC ticker map) and write run_started before anything slow (CONTEXT section 5)."""
        ticker = common.normalize_ticker(ticker)
        if goal not in events.GOALS:
            raise ToolError("bad_input", f"goal must be one of {'|'.join(events.GOALS)}")
        if validate is None:
            from .. import fund
            validate = fund.resolve_cik
        validate(ticker)
        adapter = adapter if adapter is not None else adapters.get(adapter_id)
        log = log or events.EventLog()
        run = common.new_run_id()
        log.start_run(run, ticker, goal, dict(CAPS), adapter=adapter_id, model=model, as_of=as_of)
        common.set_current_run(run)
        return cls(log, run, adapter, journal=Journal(log, run), calls=Calls(run), **kwargs)

    @classmethod
    def resume(cls, run: str, *, log: events.EventLog | None = None, adapter: Any = None,
               **kwargs: Any) -> "Controller":
        """Continue an open run from its log (after a restart). Logged events are matched, recorded replies reused."""
        log = log or events.EventLog()
        evts = log.events(run)
        if not evts:
            raise ToolError("bad_input", f"run {run} has no events")
        if evts[-1]["type"] in events.TERMINAL:
            raise ToolError("bad_input", f"run {run} is already closed ({evts[-1]['type']}); nothing to resume")
        p = evts[0]["payload"]
        adapter = adapter if adapter is not None else adapters.get(p.get("adapter") or "")
        post = [e for e in evts[1:] if e["type"] != "fetch_done"]
        return cls(log, run, adapter, journal=Journal(log, run, post), calls=Calls(run), **kwargs)

    @classmethod
    def replay(cls, source: str, *, log: events.EventLog | None = None, wait_s: float = 60.0) -> "Controller":
        """A new run from a closed one: its ledger, fetch_done events and recorded replies; no network, no model."""
        log = log or events.EventLog()
        evts = log.events(source)
        if not evts or evts[-1]["type"] not in events.TERMINAL:
            raise ToolError("bad_input", f"run {source} is not closed; only a closed run can be replayed")
        if any(e["type"] == "interjection" and e["payload"].get("command") == "kill" for e in evts):
            raise ToolError("bad_input", f"run {source} was killed; there is no complete run to replay")
        fetched = [e for e in evts if e["type"] == "fetch_done"]
        if not fetched:
            raise ToolError("bad_input", f"run {source} has no fetch_done events")
        p = evts[0]["payload"]
        run = common.new_run_id()
        src, dst = common.evidence_root() / source, common.evidence_root() / run
        for path in sorted(src.glob("E*.json")) + [src / FETCH_FILE]:
            if path.is_file():
                (dst / path.name).write_bytes(path.read_bytes())
        log.start_run(run, p["ticker"], p["goal"], p["caps"], adapter=p.get("adapter"), model=p.get("model"),
                      as_of=p.get("as_of"))
        log.append_many(run, [("fetch_done", "controller", e["payload"]) for e in fetched])
        fetch_ts = fetched[-1]["ts"]
        expected = [e for e in evts[1:] if e["type"] != "fetch_done"]
        return cls(log, run, None, journal=Journal(log, run, expected, write_expected=True, wait_s=wait_s),
                   calls=Calls(run, source=Calls.read(source)), replaying=True, as_of=p.get("as_of") or fetch_ts,
                   fetch_ts=fetch_ts, check_stale=False, sleep=lambda s: None)

    # ---- small helpers ----------------------------------------------------
    def _append(self, type_: str, actor: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self.killed.is_set():
            raise Killed()
        return self.journal.append(type_, actor, payload)

    def _cap_hit(self, cap: str, value: float) -> None:
        with self.lock:
            if cap in self.cap_reported:
                return
            self.cap_reported.add(cap)
        self._append("cap_hit", "controller", {"cap": cap, "value": value})

    def _can_take(self, pool: str, reserve: int = 0) -> bool:
        with self.lock:
            return self.used[pool] + reserve < CAPS[pool]

    def _take(self, pool: str, reserve: int = 0) -> bool:
        """One call from a pool; `reserve` keeps calls back (the verdict's core call). Refused: cap_hit, once."""
        with self.lock:
            if self.used[pool] + reserve < CAPS[pool]:
                self.used[pool] += 1
                return True
        self._cap_hit({"core": "calls", "verdict_retry": "calls"}.get(pool, pool),
                      CAPS["core"] if pool == "core" else CAPS[pool])
        return False

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        if self._sleep_fn is not time.sleep:
            self._sleep_fn(seconds)
            return
        while time.monotonic() < end:
            if self.killed.is_set():
                raise Killed()
            time.sleep(min(0.1, end - time.monotonic()))

    def _parallel(self, prefix: str, jobs: list[tuple[Callable[..., Any], tuple[Any, ...]]]) -> list[Any]:
        """Run jobs in parallel; results in job order. A kill returns at once: calls in flight are left to finish
        on their own (their events are refused, the run being closed)."""
        pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix=prefix)
        futures: list[Future] = [pool.submit(fn, *args) for fn, args in jobs]
        try:
            pending = set(futures)
            while pending:
                if self.killed.is_set():
                    raise Killed()
                _, pending = wait(pending, timeout=0.05)
            return [f.result() for f in futures]
        finally:
            pool.shutdown(wait=not self.killed.is_set(), cancel_futures=True)

    def _statuses(self, names: tuple[str, ...] | None = None) -> dict[str, tuple[str, int, str | None]]:
        return {n: (self.fetch[n]["status"], len(self.fetch[n]["ids"]), self.fetch[n].get("detail"))
                for n in (names or tuple(self.fetch)) if n in self.fetch}

    # ---- commands ---------------------------------------------------------
    def command(self, command: str, text: str | None = None, target: str | None = None) -> None:
        """From the user (server or test). kill is immediate; the rest wait for the next step boundary, except a
        resume while a rate-limit pause waits for the user."""
        if command == "kill":
            self._kill(text)
            return
        if command not in ("pause", "resume", "verdict_now", "ask"):
            raise ToolError("bad_input", "command must be pause, resume, verdict_now, kill or ask")
        if command == "ask" and not (text or "").strip():
            raise ToolError("bad_input", "ask needs a question")
        if command == "resume" and self.rate_paused:
            with self.lock:
                self._append("interjection", "user", {"kind": "command", "text": text or "resume",
                                                       "command": "resume"})
                self._append("resumed", "controller", {"reason": "user"})
            self.user_resume.set()
            return
        self.commands.put({"command": command, "text": text, "target": target})

    def _kill(self, text: str | None) -> None:
        with self.lock:
            if self.killed.is_set():
                return
            self.killed.set()
        try:
            self.log.append_many(self.run, [
                ("interjection", "user", {"kind": "command", "text": text or "kill", "command": "kill"}),
                ("run_failed", "controller", {"error": "aborted", "detail": "killed by the user"})])
        except ToolError:
            pass   # already closed

    def _boundary(self) -> None:
        """Handle queued commands (catch-up: the logged ones first). Blocks while paused."""
        while True:
            if self.killed.is_set():
                raise Killed()
            head = self.journal.peek()
            if head is not None:
                if head["type"] == "interjection":
                    p = head["payload"]
                    self._apply({"command": p.get("command") or "ask", "text": p["text"],
                                 "target": p.get("target")}, logged=p)
                    continue
                return
            try:
                cmd = self.commands.get(timeout=0.05) if self.paused else self.commands.get_nowait()
            except queue.Empty:
                if self.paused:
                    continue
                return
            self._apply(cmd)

    def _apply(self, cmd: dict[str, Any], logged: dict[str, Any] | None = None) -> None:
        command, text = cmd["command"], (cmd.get("text") or cmd["command"])
        if command == "ask":
            self._human(text, cmd.get("target"), logged)
            return
        payload: dict[str, Any] = {"kind": "command", "text": text, "command": command}
        if command == "pause":
            if self.paused:
                payload["note"] = True
                self._append("interjection", "user", payload)
                return
            self._append("interjection", "user", payload)
            self._append("paused", "controller", {"reason": "user"})
            self.paused = True
        elif command == "resume":
            if not self.paused:
                payload["note"] = True
                self._append("interjection", "user", payload)
                return
            self._append("interjection", "user", payload)
            self._append("resumed", "controller", {"reason": "user"})
            self.paused = False
        elif command == "verdict_now":
            if self.verified_once:
                self._append("interjection", "user", payload)
                self.skip_to_verdict = True
            else:   # EVENTS.md: before the first verification it is queued and noted
                payload["note"] = True
                self._append("interjection", "user", payload)
                self.verdict_pending = True

    # ---- model calls --------------------------------------------------------
    def _ask(self, call_id: str, role: str, step: str, user: str, bundle: list[str], purpose: str) -> dict[str, Any]:
        """One model call: model_call (start), the reply (recorded first), model_call (end, with ms and tokens)."""
        system = prompts.chief_system() if role == "chief" else prompts.analyst_system(role)
        base = {"step": step, "bundle": list(bundle), "purpose": purpose}
        self._append("model_call", role, base)
        t0 = time.perf_counter()
        while True:
            record = self.calls.take(call_id)
            if record is None:
                if self.replaying:
                    raise Divergence(f"no recorded reply for {call_id}")
                record = self._call_adapter(call_id, role, step, system, user)
                self.calls.put(record)
            if self.killed.is_set():
                raise Killed()
            if not record["ok"] and record["code"] == "rate_limited":
                self._rate_pause(record.get("retry_after_s"))
                continue
            break
        with self.lock:
            self.n_calls += 1
            for key, attr in (("tokens_in", "tokens_in"), ("tokens_out", "tokens_out")):
                value = record.get(key)
                current = getattr(self, attr)
                setattr(self, attr, None if value is None or current is None else current + value)
            self.costs.append(record.get("cost_usd"))
        self._append("model_call", role, dict(base, ms=round((time.perf_counter() - t0) * 1000, 1),
                                              tokens_in=record.get("tokens_in"), tokens_out=record.get("tokens_out")))
        if not record["ok"]:
            if "-token cap" in (record.get("detail") or ""):
                self._cap_hit("tokens", MAX_TOKENS[step])
            if record["code"] == "auth_missing":
                raise RunFailed("auth_missing", record.get("detail") or "no credentials for the adapter")
        return record

    def _call_adapter(self, call_id: str, role: str, step: str, system: str, user: str) -> dict[str, Any]:
        try:
            done = self.adapter.complete(run_id=self.run, role=role, system=system, user=user,
                                         max_output_tokens=MAX_TOKENS[step], timeout_s=CALL_TIMEOUT_S,
                                         model=self.model or "")
            return {"id": call_id, "ok": True, "text": adapters.redact(done.text), "tokens_in": done.input_tokens,
                    "tokens_out": done.output_tokens, "cost_usd": done.cost_usd}
        except adapters.AdapterError as exc:
            return {"id": call_id, "ok": False, "code": exc.code, "detail": exc.detail,
                    "retry_after_s": exc.retry_after_s}
        except Exception as exc:   # a bug or an unexpected provider shape: fail closed, typed
            return {"id": call_id, "ok": False, "code": "provider_unavailable",
                    "detail": f"internal error {type(exc).__name__}", "retry_after_s": None}

    def _rate_pause(self, retry_after: float | None) -> None:
        with self.rate_lock:
            payload: dict[str, Any] = {"reason": "rate_limited"}
            if retry_after is not None:
                payload["retry_after_s"] = retry_after
            auto = retry_after is not None and retry_after <= AUTO_RESUME_MAX_S and not self.auto_resumed
            self._append("paused", "controller", payload)
            if auto:
                self.auto_resumed = True
                self._sleep(retry_after)
                self._append("resumed", "controller", {"reason": "rate_limited"})
                return
            self.rate_paused = True
            try:
                while True:
                    if self.killed.is_set():
                        raise Killed()
                    head = self.journal.peek()
                    if head and head["type"] == "interjection" and head["payload"].get("command") == "resume":
                        self._append("interjection", "user", head["payload"])
                        self._append("resumed", "controller", {"reason": "user"})
                        return
                    if self.user_resume.wait(0.05):
                        self.user_resume.clear()
                        return
            finally:
                self.rate_paused = False

    # ---- replies --------------------------------------------------------------
    def _parse(self, role: str, kind: str, record: dict[str, Any] | None) -> tuple[dict[str, Any] | None, str]:
        """An analyst's JSON reply: (parsed, problem). kind report: stance and claims; answer: claims, optional
        stance, or a redirect."""
        if record is None or not record["ok"]:
            return None, f"the call failed ({record['code'] if record else 'no call'})"
        try:
            obj = trust.extract_json(record["text"])
            if kind == "answer" and "redirect" in obj:
                target = trust.canonical_target(obj.get("redirect"))
                if target is None or target == role:
                    raise ToolError("bad_output", "redirect must name another analyst: fundamental, technical or news")
                return {"redirect": target}, ""
            out: dict[str, Any] = {"claims": trust.validate_claims(obj.get("claims"))}
            raw = obj.get("stance")
            if kind == "report" or raw is not None:
                if not isinstance(raw, dict):
                    raise ToolError("bad_output", "stance must be an object with short, medium and long")
                line = "Stance: " + " ".join(f"{h}={str(raw.get(h, '')).strip()}" for h in events.HORIZONS)
                out["stance"] = trust.parse_stance(role, line)
            if len(render(out["claims"])) > events.MAX_STRING:
                raise ToolError("bad_output", "the claims are too long together; keep each one to a line")
            return out, ""
        except ToolError as exc:
            return None, exc.detail

    def _check(self, role: str, claims: list[dict[str, Any]], allowed: set[str],
               as_of: str) -> tuple[dict[str, Any], list[str]]:
        """Jev: trust.check_report, plus the lane rule (an ID outside the analyst's evidence for this step fails as
        missing_id). Returns the check and a PASS/FAIL mark per claim."""
        check = trust.check_report(self.run, render(claims), claims, as_of=as_of)
        extra = []
        for claim in claims:
            for eid in _cites(claim):
                if eid not in allowed:
                    reason = f"missing_id: {eid} is not in {prompts.NAMES[role]}'s evidence for this step"
                    extra.append({"cite": eid, "claim": str(claim.get("value") or claim["text"])[:200],
                                  "status": "FAIL", "reason": reason, "code": "missing_id"})
                    common.append_verification(self.run, eid, extra[-1]["claim"], "FAIL", "report: " + reason)
        results = (check["results"] + extra)[:60]
        failures = check["failures"] + extra
        marks = []
        for claim in claims:
            own = trust.check_claim(self.run, claim, as_of=as_of)
            bad = any(r["status"] == "FAIL" for r in own) or any(e not in allowed for e in _cites(claim))
            marks.append("FAIL" if bad else "PASS")
        return {"results": results, "failures": failures}, marks

    def _turn(self, *, role: str, kind: str, step: str, call_id: str, user: str, bundle: list[str], purpose: str,
              allowed: set[str], round_: int | str, repair: bool, on_final: Callable[..., None]) -> dict[str, Any] | None:
        """One analyst step: call, parse, check; on a bad reply or a failed check, one repair call if this unit has a
        repair slot. Writes the report/answer and verification events of each attempt; on_final(parsed, check,
        marks) writes the final ones. Returns the final parsed reply, {"redirect": role}, or None."""
        record = self._ask(call_id, role, step, user, bundle, purpose)
        parsed, problem = self._parse(role, kind, record)
        if parsed and "redirect" in parsed:
            return parsed
        check, marks = self._check(role, parsed["claims"], allowed, self.as_of) if parsed else (None, [])
        failed = bool(problem) or bool(check and check["failures"])
        if not failed:
            on_final(parsed, check, marks)
            return dict(parsed, marks=marks)
        if not record["ok"] and record["code"] not in ("bad_output", "cap_exceeded"):
            return None   # the provider failed (timeout, unavailable): a repair would not help
        if not repair:   # no repair slot was left for this unit when the step began
            self._cap_hit("repair", CAPS["repair"])
            if parsed:
                on_final(parsed, check, marks)
                return dict(parsed, marks=marks)
            return None
        if parsed:
            on_final(parsed, check, marks, final=False)
        if not self._take("repair"):
            return dict(parsed, marks=marks) if parsed else None
        lines = [problem] if problem else [f"{r['reason']} (cite {r['cite'] or 'none'}, claim {r['claim']})"
                                           for r in check["failures"]]
        fix = (user.replace(f"STEP: {step}", "STEP: repair", 1) + "\n\nREPAIR: your previous reply failed these checks. "
               "Reply again with the same JSON shape, fixing them; drop any claim you cannot back.\n"
               + prompts.data_block(lines[:20]))
        record = self._ask(f"{call_id}/repair", role, "repair", fix, bundle, "repair")
        parsed2, _ = self._parse(role, kind, record)
        if parsed2 and "redirect" in parsed2:
            parsed2 = None
        if parsed2 is None:
            return dict(parsed, marks=marks) if parsed else None
        check2, marks2 = self._check(role, parsed2["claims"], allowed, self.as_of)
        on_final(parsed2, check2, marks2)
        return dict(parsed2, marks=marks2)

    # ---- fetch ------------------------------------------------------------------
    def _fetch_phase(self) -> None:
        t0 = time.perf_counter()
        logged = [e for e in self.log.events(self.run) if e["type"] == "fetch_done"]
        done = {e["payload"]["connector"] for e in logged}
        missing = [n for n in self.connector_names if n not in done]
        if missing and self.journal.catching_up:
            missing = []   # the run went past its fetch phase without them: they were not part of it
        if missing:
            def report(result: connectors.Result) -> None:
                if result.connector == "move" and result.status == "ok" and result.data:
                    rows = result.data.get("sessions") or []
                    if rows:
                        common.write_atomic(common.evidence_root() / self.run / FETCH_FILE, json.dumps(
                            {"move_window": [rows[0]["session"], result.data.get("as_of") or rows[-1]["session"]]}))
                items = [("fetch_done", "controller", p) for p in connectors.payloads(self.run, result)]
                self.log.append_many(self.run, items)
            fetched = connectors.fetch_within(self.run, self.ticker, missing, self.budget_s, report)
            self.background = fetched.background
            logged = [e for e in self.log.events(self.run) if e["type"] == "fetch_done"]
        for e in logged:
            p = e["payload"]
            item = self.fetch.setdefault(p["connector"], {"status": p["status"], "ids": [], "detail": p.get("detail")})
            item["ids"] += [x["id"] for x in p["entries"]]
        self.fetch_ts = self.forced_fetch_ts or logged[-1]["ts"]
        self.as_of = self.forced_as_of or self.user_as_of or self.fetch_ts
        for role, names in LANES.items():
            ids = [eid for n in names if n in self.fetch for eid in self.fetch[n]["ids"]]
            self.lane_ids[role] = trust.usable(self.run, ids, self.as_of)
        self.ms_by_step["fetch"] = round((time.perf_counter() - t0) * 1000, 1)

    # ---- round 1 ------------------------------------------------------------------
    def _analyst_header(self, step: str, role: str) -> list[str]:
        return prompts.header(step, role, self.ticker, self.goal, self.headline) + \
            ["CONNECTORS:"] + prompts.status_lines(self._statuses(LANES[role]))

    def _round1(self) -> None:
        t0 = time.perf_counter()
        units = []
        for role in ANALYSTS:
            if not self.lane_ids[role]:
                units.append((role, False))
            else:
                units.append((role, self._take("core")))
        slots = set(ANALYSTS[:CAPS["repair"] - self.used["repair"]])
        self._parallel("round1", [(self._round1_unit, (role, called, role in slots)) for role, called in units])
        self.verified_once = True
        if self.verdict_pending:
            self.skip_to_verdict = True
        self.ms_by_step["round1"] = round((time.perf_counter() - t0) * 1000, 1)

    def _no_report(self, role: str, why: str) -> None:
        stance = {h: NO_DATA[role] for h in events.HORIZONS}
        self._append("report", role, {"text": f"No usable report from {prompts.NAMES[role]}: {why}. Treated as no "
                                              "data.", "stance": stance})
        self.reports[role] = {"claims": [], "marks": [], "stance": stance, "cites": set()}
        self.stance[role] = {h: "no_data" for h in events.HORIZONS}

    def _round1_unit(self, role: str, called: bool, repair: bool) -> None:
        if not called:
            names = ", ".join(f"{n} {self.fetch[n]['status']}" if n in self.fetch else f"{n} not run"
                              for n in LANES[role])
            self._no_report(role, f"no usable evidence in this lane ({names})" if not self.lane_ids[role]
                            else "no core call left")
            return
        ids = self.lane_ids[role]
        user = "\n".join(self._analyst_header("round1", role) + [
            "EVIDENCE:", prompts.evidence_block(self.run, ids),
            "TASK: report on the evidence above for each horizon, with a stance per horizon."])

        withheld: dict[str, bool] = {}

        def final(parsed: dict[str, Any], check: dict[str, Any], marks: list[str], final: bool = True) -> None:
            visible = shown(parsed["claims"])
            if visible:
                self._append("report", role, {"text": render(visible), "stance": parsed["stance"], "claims": visible})
            else:
                self._append("report", role, {"text": WITHHELD + ". Treated as no data.",
                                              "stance": {h: NO_DATA[role] for h in events.HORIZONS}})
            withheld["final"] = not visible
            payload: dict[str, Any] = {"role": role, "round": 1, "results": check["results"]}
            if final and role == "news":
                checks, notes = self._crosschecks(parsed["claims"], marks)
                self.crosscheck_notes = notes
                self.crosschecks = checks
                if checks:
                    payload["crosschecks"] = checks
            self._append("verification", "controller", payload)

        out = self._turn(role=role, kind="report", step="round1", call_id=f"round1/{role}", user=user, bundle=ids,
                         purpose="round 1 report", allowed=set(ids), round_=1, repair=repair, on_final=final)
        if out is None or "stance" not in out:
            self._no_report(role, "the reply did not match the required format, after one repair")
            return
        if withheld.get("final"):
            self.reports[role] = {"claims": [], "marks": [], "stance": {h: NO_DATA[role] for h in events.HORIZONS},
                                  "cites": set()}
            self.stance[role] = {h: "no_data" for h in events.HORIZONS}
            return
        kept = [(c, m) for c, m in zip(out["claims"], out["marks"]) if c in shown(out["claims"])]
        self.reports[role] = {"claims": [c for c, _ in kept], "marks": [m for _, m in kept], "stance": out["stance"],
                              "cites": {e for c, _ in kept for e in _cites(c)}}
        self.stance[role] = {h: trust.confidence_stance(role, v) for h, v in out["stance"].items()}

    # ---- cross-checks (CONTEXT section 4) ---------------------------------------------
    def _crosschecks(self, claims: list[dict[str, Any]], marks: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
        """For each news entry Remy cites in a PASS claim: a filing near that date (Theo's lane) and the news gate's
        state for that session (Iris's lane), from move's evidence. Dates outside the window move checked are not
        cross-checked (said so to Yoko), never reported as "none"."""
        window = None
        path = common.evidence_root() / self.run / FETCH_FILE
        if path.is_file():
            window = json.loads(path.read_text(encoding="utf-8")).get("move_window")
        move_ids = self.fetch.get("move", {}).get("ids", [])
        moves = [common.read_evidence(self.run, eid) for eid in move_ids]
        moves = [m for m in moves if m]
        states = {m["period"]: m for m in moves if m.get("unit") == "state"}
        zs = {m["period"]: m for m in moves if m.get("unit") == "sd" and str(m["fact"]).startswith("Company-specific")}
        filings = [m for m in moves if m.get("unit") == "label" and str(m.get("period", ""))[:4].isdigit()]
        checks, notes, seen = [], [], set()
        for claim, mark in zip(claims, marks):
            if mark != "PASS":
                continue
            for eid in _cites(claim):
                entry = common.read_evidence(self.run, eid)
                if not entry or entry.get("tool") != "news.py" or eid in seen:
                    continue
                seen.add(eid)
                day = str(entry.get("period", ""))[:10]
                try:
                    when = datetime.strptime(day, "%Y-%m-%d")
                except ValueError:
                    notes.append(f"{eid}: not cross-checked (no single date)")
                    continue
                if not window or not (window[0] <= day <= window[1]):
                    notes.append(f"{eid}: not cross-checked (outside the dates the news gate checked"
                                 f"{f', {window[0]} to {window[1]}' if window else ''})")
                    continue
                near = [f["id"] for f in filings
                        if abs((datetime.strptime(f["period"][:10], "%Y-%m-%d") - when).days) <= NEAR_FILING_DAYS]
                check: dict[str, Any] = {"news_cite": eid, "filing": "found" if near else "none"}
                state = states.get(day)
                if state:
                    move: dict[str, Any] = {"label": str(state["value"])}
                    if day in zs and isinstance(zs[day].get("value"), (int, float)):
                        move["z"] = zs[day]["value"]
                    check["move"] = move
                    note = f"gate state {state['id']}"
                else:
                    note = "no abnormal move recorded by the news gate that session (QUIET)"
                check["note"] = (f"8-K {', '.join(near)} within {NEAR_FILING_DAYS} days; " if near else
                                 f"no 8-K within {NEAR_FILING_DAYS} days; ") + note
                checks.append(check)
        return checks[:20], notes[:20]

    # ---- round 2 ----------------------------------------------------------------------
    def _debate_lines(self) -> list[str]:
        lines = []
        for role in ANALYSTS:
            rep = self.reports.get(role)
            if rep is None:
                continue
            stance = rep["stance"]
            lines.append(f"{prompts.NAMES[role]} ({role}) stance: " +
                         ", ".join(f"{h}={stance[h]}" for h in events.HORIZONS))
            lines += [f"  {line}" for line in prompts.claim_lines(rep["claims"], rep["marks"])]
        for c in self.crosschecks:
            move = c.get("move") or {}
            lines.append(f"cross-check {c['news_cite']}: filing {c['filing']}; move "
                         f"{move.get('label', 'not recorded')}{' z ' + str(move['z']) if 'z' in move else ''}"
                         f"; {c.get('note', '')}")
        lines += [f"cross-check {n}" for n in self.crosscheck_notes]
        return lines

    def _questions(self) -> list[dict[str, Any]]:
        t0 = time.perf_counter()
        required = trust.primaries_disagree(self.headline, self.stance)
        if not self._take("core", reserve=1):
            return []
        all_ids = sorted({e for rep in self.reports.values() for e in rep["cites"]}, key=lambda x: int(x[1:]))
        user = "\n".join(prompts.header("round2", "chief", self.ticker, self.goal, self.headline) + [
            "CONNECTORS:", *prompts.status_lines(self._statuses()),
            "ROUND 1 (code marks each claim PASS or FAIL):", prompts.data_block(self._debate_lines()),
            "CITED EVIDENCE:", prompts.evidence_block(self.run, all_ids),
            (f"The primaries disagree on the {self.headline} horizon: ask at least one question." if required else
             "Ask 0 to 3 questions, only where an answer would change the verdict.")])
        record = self._ask("round2/questions", "chief", "round2", user, all_ids, "questions")
        questions, problem = self._parse_questions(record, required)
        if problem and (record["ok"] or record.get("code") in ("bad_output", "cap_exceeded")):
            if self._take("repair"):
                fix = (user.replace("STEP: round2", "STEP: repair", 1) + "\n\nREPAIR: your previous reply failed: "
                       + prompts.clean(problem) + ". Reply again with the questions JSON.")
                record = self._ask("round2/questions/repair", "chief", "repair", fix, all_ids, "repair")
                questions, problem = self._parse_questions(record, required)
        for q in questions or []:
            self._append("question", "chief", {"target": q["target"], "question": q["question"], "cites": q["cites"]})
        self.ms_by_step["questions"] = round((time.perf_counter() - t0) * 1000, 1)
        return questions or []

    def _parse_questions(self, record: dict[str, Any], required: bool) -> tuple[list[dict[str, Any]] | None, str]:
        if not record["ok"]:
            return None, f"the call failed ({record['code']})"
        try:
            return trust.parse_questions(self.run, record["text"], required=required, as_of=self.as_of), ""
        except ToolError as exc:
            return None, exc.detail

    def _answers(self, questions: list[dict[str, Any]]) -> None:
        t0 = time.perf_counter()
        called = [self._take("core", reserve=1) for _ in questions]
        free = CAPS["repair"] - self.used["repair"]
        slots = {i for i, ok in enumerate(called) if ok and i < free}
        results = self._parallel("round2", [(self._answer_unit, (i, q, i in slots))
                                            for i, q in enumerate(questions) if called[i]])
        for result in results:   # stances change in question order, never in finishing order
            if result and result.get("stance_used"):
                self.stance[result["role"]] = result["stance_used"]
        self.ms_by_step["round2"] = round((time.perf_counter() - t0) * 1000, 1)

    def _answer_unit(self, i: int, q: dict[str, Any], repair: bool, role: str | None = None,
                     redirected: bool = False) -> dict[str, Any] | None:
        role = role or q["target"]
        bundle = list(dict.fromkeys(self.lane_ids[role] + q["cites"]))
        allowed = set(bundle)
        own = self.reports.get(role, {"claims": [], "marks": []})
        user = "\n".join(self._analyst_header("round2", role) + [
            "EVIDENCE:", prompts.evidence_block(self.run, bundle),
            "YOUR ROUND 1 CLAIMS (code marks):", prompts.data_block(prompts.claim_lines(own["claims"], own["marks"])),
            "QUESTION FROM YOKO:", prompts.data_block([q["question"]]),
            "TASK: answer the question from the evidence above."])
        holder: dict[str, Any] = {}

        def final(parsed: dict[str, Any], check: dict[str, Any], marks: list[str], final: bool = True) -> None:
            visible = shown(parsed["claims"])
            cites = list(dict.fromkeys(e for c in visible for e in _cites(c)))
            payload: dict[str, Any] = {"text": render(visible) if visible else WITHHELD + ".", "cites": cites}
            shift = False
            if "stance" in parsed:
                payload["stance"] = parsed["stance"]
                r1 = self.reports.get(role, {}).get("stance") or {h: NO_DATA[role] for h in events.HORIZONS}
                shift = trust.unsupported_shift(r1, parsed["stance"], sorted(self.reports.get(role, {}).get(
                    "cites", set())), cites)
            self._append("answer", role, payload)
            self._append("verification", "controller", {"role": role, "round": 2, "results": check["results"],
                                                        "unsupported_shift": shift})
            if final and "stance" in parsed and not shift:
                holder["stance_used"] = {h: trust.confidence_stance(role, v) for h, v in parsed["stance"].items()}

        suffix = "/redirected" if redirected else ""
        out = self._turn(role=role, kind="answer", step="round2", call_id=f"round2/q{i + 1}/{role}{suffix}",
                         user=user, bundle=bundle, purpose=f"answer to question {i + 1}", allowed=allowed, round_=2,
                         repair=repair, on_final=final)
        if out and "redirect" in out:
            target = out["redirect"]
            self._append("answer", role, {"text": f"Redirect: {target} (outside the {role} lane)", "cites": [],
                                          "redirect": target})
            if redirected:
                self._cap_hit("rounds", CAPS["rounds"])
                return None
            if not self._take("core", reserve=1):
                return None
            return self._answer_unit(i, q, False, role=target, redirected=True)
        if out is None:
            self._append("answer", role, {"text": f"No usable answer from {prompts.NAMES[role]} (the reply did not "
                                                  "match the required format).", "cites": []})
            return None
        kept = [(c, m) for c, m in zip(out["claims"], out["marks"]) if c in shown(out["claims"])]
        self.answers.append({"i": i, "role": role, "question": q["question"], "claims": [c for c, _ in kept],
                             "marks": [m for _, m in kept]})
        return {"role": role, "stance_used": holder.get("stance_used")}

    # ---- people's questions (human pool) ------------------------------------------------
    def _human(self, text: str, target: str | None, logged: dict[str, Any] | None) -> None:
        raw = (target or "").strip().lower()
        role = "chief" if raw in ("", "chief", "yoko") else trust.canonical_target(raw)
        payload: dict[str, Any] = {"kind": "question", "text": text[:events.MAX_STRING]}
        if raw and role:
            payload["target"] = role
        if role:
            payload["routed_to"] = role
        if logged is not None:
            if logged.get("user_evidence"):
                payload["user_evidence"] = logged["user_evidence"]
        else:
            user_ids = trust.user_numbers(self.run, text)
            if user_ids:
                payload["user_evidence"] = user_ids
        ok = role is not None and self._can_take("human")
        if not ok:
            payload["note"] = True
        self._append("interjection", "user", payload)
        if role is None:
            return
        if not self._take("human"):
            return
        self._human_call(role, text, payload.get("user_evidence", []), redirected=False)

    def _human_call(self, role: str, text: str, user_ids: list[str], redirected: bool) -> None:
        with self.lock:
            n = self.used["human"]
        fetched = [e for item in self.fetch.values() for e in item["ids"]]
        base = fetched if role == "chief" else self.lane_ids.get(role, [])
        bundle = list(dict.fromkeys(trust.usable(self.run, base, self.as_of) + user_ids))
        header = (prompts.header("human", role, self.ticker, self.goal, self.headline) + ["CONNECTORS:"] +
                  prompts.status_lines(self._statuses(None if role == "chief" else LANES[role])))
        lines = header + ["EVIDENCE:", prompts.evidence_block(self.run, bundle)]
        if role == "chief" and self.reports:
            lines += ["THE DEBATE SO FAR (code marks):", prompts.data_block(self._debate_lines())]
        lines += ["QUESTION FROM A PERSON (unverified; numbers in it are user_supplied evidence, never support for "
                  "a fact):", prompts.data_block([text]), "TASK: answer the question from the evidence above."]
        record = self._ask(f"human/{n}/{role}", role, "human", "\n".join(lines), bundle, "question from a person")
        parsed, _ = self._parse(role, "answer", record)
        if role == "chief" and parsed and "redirect" in parsed:
            parsed = None   # the chief answers for the desk; it never redirects
        if parsed and "redirect" in parsed:
            target = parsed["redirect"]
            self._append("answer", role, {"text": f"Redirect: {target} (outside the {role} lane)", "cites": [],
                                          "redirect": target})
            if not redirected and self._take("human"):
                self._human_call(target, text, user_ids, redirected=True)
            return
        if parsed is None:
            self._append("answer", role, {"text": "No usable answer (the reply did not match the required format).",
                                          "cites": []})
            return
        parsed.pop("stance", None)   # a person's question never moves a stance
        now = max(self.as_of, common.utc_iso())
        check, _ = self._check(role, parsed["claims"], set(bundle), now)
        visible = shown(parsed["claims"])
        cites = list(dict.fromkeys(e for c in visible for e in _cites(c)))
        self._append("answer", role, {"text": render(visible) if visible else WITHHELD + ".", "cites": cites})
        self._append("verification", "controller", {"role": role, "round": "human", "results": check["results"]})

    # ---- verdict --------------------------------------------------------------------------
    def _verdict(self) -> None:
        t0 = time.perf_counter()
        if self.check_stale:
            age = (datetime.now(timezone.utc) - _parse_ts(self.fetch_ts)).total_seconds()
            if age > STALE_AFTER_S:
                raise RunFailed("stale_data", f"the evidence was fetched at {self.fetch_ts}, more than 24 hours "
                                              "ago; start a new run (DECISIONS A30)")
        latest = common.latest_verifications(self.run)
        proofs = [eid for eid, r in sorted(latest.items(), key=lambda kv: common._id_number(kv[0]))
                  if eid != common.ADVICE_ID and r["result"] == "PASS"
                  and not trust.fact_support(common.read_evidence(self.run, eid) or {})]
        if len(proofs) < 3:
            raise RunFailed("no_data", VERDICT_FAILED[:-1] + ": fewer than three PASS-verified citations.")
        if not self._take("core"):
            raise RunFailed("cap_exceeded", VERDICT_FAILED)
        qa = []
        for a in sorted(self.answers, key=lambda x: (x["i"], x["role"])):
            qa.append(f"Q{a['i'] + 1} to {a['role']}: {a['question']}")
            qa += [f"  {line}" for line in prompts.claim_lines(a["claims"], a["marks"])]
        user = "\n".join(prompts.header("verdict", "chief", self.ticker, self.goal, self.headline) + [
            "CONNECTORS:", *prompts.status_lines(self._statuses()),
            "ROUND 1 (code marks each claim PASS or FAIL):", prompts.data_block(self._debate_lines()),
            "ROUND 2:", prompts.data_block(qa or ["no questions"]),
            "PASS-VERIFIED EVIDENCE (proofs must come from here):", prompts.evidence_block(self.run, proofs),
            "TASK: write the verdict JSON."])
        record = self._ask("verdict/1", "chief", "verdict", user, proofs, "verdict")
        verdict, problem = self._parse_verdict(record)
        if verdict is None:
            if not self._take("verdict_retry"):
                raise RunFailed("bad_output", VERDICT_FAILED)
            fix = user + "\n\nRETRY: your previous verdict was refused: " + prompts.clean(problem) + \
                ". Reply again with the verdict JSON."
            record = self._ask("verdict/2", "chief", "verdict", fix, proofs, "verdict retry")
            verdict, problem = self._parse_verdict(record)
            if verdict is None:
                raise RunFailed("bad_output", VERDICT_FAILED)
        directions = {h: verdict["horizons"][h]["direction"] for h in events.HORIZONS}
        stances = {role: self.stance.get(role, {h: "no_data" for h in events.HORIZONS}) for role in ANALYSTS}
        scored = confidence.for_run(self.run, directions, stances)
        payload = trust.verdict_payload(self.run, verdict, scored, self.goal)
        self._append("verdict", "chief", payload)
        self.log.save_verdict(self.run, self.ticker, self.as_of, self.adapter_id, self.model, payload)
        self.result["verdict"] = payload
        self.ms_by_step["verdict"] = round((time.perf_counter() - t0) * 1000, 1)

    def _parse_verdict(self, record: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if not record["ok"]:
            return None, f"the call failed ({record['code']})"
        try:
            return trust.parse_verdict(self.run, record["text"], as_of=self.as_of), ""
        except ToolError as exc:
            return None, exc.detail

    # ---- the run ----------------------------------------------------------------------------
    def run_all(self) -> dict[str, Any]:
        """Run (or continue) to the end. Returns {"status": finished|failed|aborted, "verdict"?, "error"?}."""
        t0 = time.perf_counter()
        try:
            self._fetch_phase()
            self._boundary()
            self._round1()
            self._boundary()
            if not self.skip_to_verdict:
                questions = self._questions()
                self._boundary()
                if questions and not self.skip_to_verdict:
                    self._answers(questions)
                    self._boundary()
            self._verdict()
            cost = None if not self.costs or any(c is None for c in self.costs) else round(sum(self.costs), 6)
            self._append("run_finished", "controller", {
                "calls": self.n_calls, "tokens_in": self.tokens_in, "tokens_out": self.tokens_out, "cost_usd": cost,
                "ms_total": round((time.perf_counter() - t0) * 1000, 1), "ms_by_step": self.ms_by_step})
            self.result["status"] = "finished"
        except Killed:
            self.result = {"status": "aborted"}
        except RunFailed as exc:
            self._fail(exc.error, exc.detail)
        except Divergence as exc:
            self._fail("replay_diverged" if self.replaying else "resume_diverged", str(exc), direct=True)
        except ToolError as exc:
            if self.killed.is_set():
                self.result = {"status": "aborted"}
            else:
                self._fail(exc.code, exc.detail, direct=True)
        except Exception as exc:
            if self.killed.is_set():
                self.result = {"status": "aborted"}
            else:
                self._fail("internal_error", f"{type(exc).__name__} in the controller", direct=True)
        return self.result

    def _fail(self, error: str, detail: str, direct: bool = False) -> None:
        self.result = {"status": "failed", "error": error, "detail": detail}
        payload = {"error": error, "detail": detail[:events.MAX_STRING]}
        try:
            if direct:
                self.log.append(self.run, "run_failed", "controller", payload)
            else:
                self._append("run_failed", "controller", payload)
        except (Killed, ToolError, Divergence):
            pass

    def wait_background(self, timeout_s: float) -> list[str]:
        """Give connectors still filling the cache up to timeout_s to finish (the CLI, after the card). Returns the
        names still running."""
        end = time.monotonic() + timeout_s
        for thread in self.background:
            thread.join(max(0.0, end - time.monotonic()))
        return [t.name.removeprefix("connector-") for t in self.background if t.is_alive()]
