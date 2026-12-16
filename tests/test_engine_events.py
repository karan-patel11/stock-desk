"""engine/events.py (B1): the run log against docs/contracts/EVENTS.md, ordering, closed runs, concurrent writers,
reopening after a kill, no missed wake-ups (with a streaming latency measurement) and the store tables."""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import statistics
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from stockdesk import common
from stockdesk.common import ToolError
from stockdesk.engine import events
from stockdesk.engine.events import EventLog

ROOT = Path(__file__).resolve().parent.parent
CAPS = {"calls": 14, "core": 8, "repair": 5, "verdict_retry": 1, "rounds": 2, "human": 3}
STANCE = {"short": "bullish", "medium": "neutral", "long": "no_data"}
VERDICT = {
    "headline": "Medium term leans bullish on margin recovery [E1]",
    "horizons": {h: {"direction": "bullish", "confidence": "medium", "why": "Margins recovered [E1]"}
                 for h in ("short", "medium", "long")},
    "proofs": ["E1", "E2", "E3"],
    "flips": [{"kind": "metric_threshold", "text": "Gross margin falls back below its year-ago level", "ref": "E1"}],
    "disagreement": "none",
    "citations": {"verified": 9, "total": 10, "corrected": 1},
    "advice_scan": {"checked": True, "matches": []},
    "disclaimer": "Research only, not financial advice.",
}
# One valid payload per type (EVENTS.md required fields).
VALID = {
    "run_started": ("controller", {"ticker": "NKE", "goal": "medium", "caps": CAPS}),
    "fetch_done": ("controller", {"connector": "fund", "status": "ok", "entries": [
        {"id": "E1", "fact": "Revenue", "value": 1.0, "unit": "USD", "period": "2025-08-31", "source": "SEC",
         "source_tier": "T1", "locator": "x", "url": "https://data.sec.gov/x", "derived_from": [],
         "available_at": "2025-10-01T20:05:00Z"}]}),
    "model_call": ("fundamental", {"step": "round1", "bundle": ["E1"], "purpose": "round 1 report"}),
    "report": ("fundamental", {"text": "Revenue 12.4B [E1]", "stance": STANCE}),
    "verification": ("controller", {"role": "fundamental", "round": 1,
                                    "results": [{"cite": "E1", "claim": "12.4B", "status": "PASS", "reason": ""}]}),
    "question": ("chief", {"target": "technical", "question": "Does the trend hold?", "cites": ["E4"]}),
    "answer": ("technical", {"text": "Yes, above SMA200 [E4]", "cites": ["E4"]}),
    "interjection": ("user", {"kind": "question", "text": "What about margins?"}),
    "paused": ("controller", {"reason": "user"}),
    "resumed": ("controller", {"reason": "rate_limited"}),
    "cap_hit": ("controller", {"cap": "repair", "value": 5}),
    "verdict": ("chief", VERDICT),
    "run_failed": ("controller", {"error": "rate_limited"}),
    "run_finished": ("controller", {"calls": 9, "tokens_in": None, "tokens_out": None, "cost_usd": None}),
}


@pytest.fixture
def log(tmp_path):
    return EventLog(tmp_path / "stockdesk.db")


def started(log, run_id="r-20261215-01"):
    log.start_run(run_id, "NKE", "medium", CAPS)
    return run_id


def bad(type_, actor, payload, message):
    with pytest.raises(ToolError) as err:
        events.validate(type_, actor, payload)
    assert err.value.code == "bad_output" and message in err.value.detail, err.value.detail


# ---------------- validation ----------------

def test_every_type_has_a_valid_example():
    assert set(VALID) == set(events.TYPES) and len(events.TYPES) == 14
    for type_, (actor, payload) in VALID.items():
        assert events.validate(type_, actor, payload) == actor


def test_unknown_type_actor_and_missing_keys():
    bad("speech", "chief", {}, "unknown event type")
    bad("report", "robot", VALID["report"][1], "unknown actor")
    bad("report", "fundamental", {"text": "x"}, "missing stance")
    bad("report", "fundamental", "text", "payload must be an object")


@pytest.mark.parametrize("type_, actor", [("report", "chief"), ("question", "fundamental"), ("verdict", "news"),
                                          ("interjection", "controller"), ("run_finished", "user")])
def test_actor_must_be_allowed_to_write_the_type(type_, actor):
    bad(type_, actor, VALID[type_][1], "may not write")


def test_sentiment_is_an_alias_of_news():
    payload = {"text": "Coverage is thin", "stance": {"short": "neutral", "medium": "insufficient_coverage",
                                                      "long": "positive"}}
    assert events.validate("report", "sentiment", payload) == "news"
    bad("report", "fundamental", payload, "stance.medium")   # news vocabulary is news-only


def test_ms_is_allowed_everywhere_and_checked():
    assert events.validate("report", "fundamental", dict(VALID["report"][1], ms=812)) == "fundamental"
    bad("report", "fundamental", dict(VALID["report"][1], ms=-1), "ms must be")


@pytest.mark.parametrize("type_", sorted(events.TYPES))
def test_unlisted_top_level_keys_are_refused(type_):
    """DECISIONS A17: only the keys EVENTS.md lists, required plus optional."""
    actor, payload = VALID[type_]
    bad(type_, actor, dict(payload, some_future_field=1), "outside the contract: some_future_field")


def test_every_listed_optional_key_is_accepted():
    for type_, keys in events.OPTIONAL.items():
        assert set(events.REQUIRED[type_]).isdisjoint(keys)
    events.validate("run_started", "controller", dict(VALID["run_started"][1], as_of="2026-12-15", adapter="a",
                                                      model="m"))
    events.validate("interjection", "user", dict(VALID["interjection"][1], routed_to="technical", note=True))


@pytest.mark.parametrize("type_, nested, message", [
    ("fetch_done", lambda p: p["entries"][0].update(tool="fund.py"), "entries[0] has keys outside"),
    ("verification", lambda p: p["results"][0].update(score=1), "results[0] has keys outside"),
    ("verdict", lambda p: p["horizons"]["short"].update(score=1), "horizons.short has keys outside"),
    ("verdict", lambda p: p["flips"][0].update(weight=1), "flips[0] has keys outside"),
    ("verdict", lambda p: p["citations"].update(rate=1.0), "citations has keys outside"),
    ("verdict", lambda p: p["advice_scan"].update(model="x"), "advice_scan has keys outside"),
])
def test_unlisted_nested_keys_are_refused(type_, nested, message):
    actor, payload = VALID[type_]
    payload = json.loads(json.dumps(payload))
    nested(payload)
    bad(type_, actor, payload, message)


def test_fetch_entry_projects_a_ledger_entry_onto_the_contract(run_id):
    from stockdesk import common
    entry = common.write_evidence(run_id, tool="fund.py", fact="Revenue", value=1.0, unit="USD", period="2025-08-31",
                                  source="SEC", url="", locator="x", source_tier="T1")
    projected = events.fetch_entry(entry)
    assert set(projected) == set(events.ENTRY_KEYS)
    events.validate("fetch_done", "controller", {"connector": "fund", "status": "ok", "entries": [projected]})


@pytest.mark.parametrize("type_, change, message", [
    ("run_started", {"goal": "forever"}, "goal"),
    ("run_started", {"caps": {"calls": 14}}, "caps"),
    ("run_started", {"caps": dict(CAPS, calls=True)}, "caps"),
    ("fetch_done", {"status": "maybe"}, "status"),
    ("fetch_done", {"entries": [{"id": "12", "fact": "x"}]}, "evidence ID"),
    ("fetch_done", {"entries": [{"id": "E1", "fact": "x", "source_tier": "T9"}]}, "source_tier"),
    ("model_call", {"step": "round3"}, "step"),
    ("model_call", {"bundle": ["E1", "oops"]}, "bundle"),
    ("report", {"stance": {"short": "bullish", "medium": "bullish"}}, "stance"),
    ("report", {"stance": dict(STANCE, long="moon")}, "stance.long"),
    ("report", {"claims": [{"type": "opinion", "text": "x"}]}, "type must be"),
    ("verification", {"round": 3}, "round"),
    ("verification", {"results": [{"cite": "E1", "status": "OK"}]}, "status"),
    ("verification", {"unsupported_shift": "yes"}, "unsupported_shift"),
    ("question", {"target": "chief"}, "target"),
    ("answer", {"corrects": "twelve"}, "corrects"),
    ("interjection", {"kind": "command"}, "command"),
    ("interjection", {"kind": "command", "command": "sell"}, "command"),
    ("paused", {"reason": "bored"}, "reason"),
    ("cap_hit", {"cap": "money"}, "cap"),
    ("run_failed", {"error": "Something Broke"}, "typed error"),
    ("run_finished", {"calls": -1}, "calls"),
    ("run_finished", {"cost_usd": float("inf")}, "cost_usd"),
])
def test_bad_values_are_refused(type_, change, message):
    actor, payload = VALID[type_]
    bad(type_, actor, dict(payload, **change), message)


@pytest.mark.parametrize("change, message", [
    ({"proofs": ["E1", "E1", "E2"]}, "exactly 3"),
    ({"horizons": {"short": VERDICT["horizons"]["short"]}}, "exactly short, medium and long"),
    ({"horizons": {h: dict(v, direction="up") for h, v in VERDICT["horizons"].items()}}, "direction"),
    ({"horizons": {h: dict(v, confidence=None) for h, v in VERDICT["horizons"].items()}}, "null only with"),
    ({"not_enough_evidence": True}, "must be null when"),
    ({"citations": {"verified": 11, "total": 10, "corrected": 0}}, "verified <= total"),
    ({"flips": [{"kind": "vibes", "text": "x"}]}, "kind"),
    ({"disclaimer": None}, "disclaimer"),
    ({"disclaimer": "For information."}, "disclaimer"),
    ({"advice_scan": "PASS"}, "advice_scan must be"),
    ({"advice_scan": {"checked": False, "matches": []}}, "checked with no matches"),
    ({"advice_scan": {"checked": True, "matches": ["buy"]}}, "checked with no matches"),
    ({"headline": "A strong buy on margins"}, "advice wording"),
    ({"flips": [{"kind": "event", "text": "Price target raised"}]}, "advice wording"),
])
def test_verdict_rules(change, message):
    bad("verdict", "chief", dict(VERDICT, **change), message)


def test_verdict_without_disclaimer_is_missing_a_required_key():
    payload = {k: v for k, v in VERDICT.items() if k != "disclaimer"}
    bad("verdict", "chief", payload, "missing disclaimer")


@pytest.mark.parametrize("result, ok", [
    ({"cite": "E1", "claim": "15.0B", "status": "FAIL", "reason": "off_large: 21.0% from the stored 12.4B"}, True),
    ({"cite": "E1", "claim": "15.0B", "status": "FAIL", "reason": "off_large: x", "code": "off_large"}, True),
    ({"cite": "E1", "claim": "15.0B", "status": "FAIL", "reason": "value_differs"}, False),
    ({"cite": "E1", "claim": "15.0B", "status": "FAIL", "reason": "wrong_value: x"}, False),
    ({"cite": "E1", "claim": "15.0B", "status": "FAIL", "reason": "off_large: x", "code": "off_small"}, False),
])
def test_fail_results_carry_a_failure_code(result, ok):
    payload = dict(VALID["verification"][1], results=[result])
    if ok:
        assert events.validate("verification", "controller", payload) == "controller"
    else:
        bad("verification", "controller", payload, "failure code")


def test_trust_results_are_valid_verification_results(run_id):
    from stockdesk.engine import trust
    eid = common.write_evidence(run_id, tool="t.py", fact="Revenue, NKE", value=12_400_000_000, unit="USD",
                                period="2025-06-01/2025-08-31", source="fixture", url="", locator="x",
                                source_tier="T1")["id"]
    out = trust.check_report(run_id, f"Revenue was 15.0B [{eid}] and 3.3B.")
    payload = {"role": "fundamental", "round": 1, "results": out["results"]}
    assert out["failures"] and events.validate("verification", "controller", payload) == "controller"


def test_verdict_with_not_enough_evidence():
    payload = dict(VERDICT, not_enough_evidence=True,
                   horizons={h: dict(v, confidence=None) for h, v in VERDICT["horizons"].items()})
    assert events.validate("verdict", "chief", payload) == "chief"


def test_size_limits_count_characters_and_utf8_bytes():
    bad("report", "fundamental", dict(VALID["report"][1], text="x" * 2001), "longer than 2000")
    many = [{"cite": "E1", "claim": "é" * 900, "status": "PASS", "reason": ""} for _ in range(12)]
    bad("verification", "controller", dict(VALID["verification"][1], results=many), "larger than 20000 bytes")


def test_nan_is_refused():
    bad("cap_hit", "controller", {"cap": "tokens", "value": float("nan")}, "value")
    bad("report", "fundamental", dict(VALID["report"][1], ms=float("nan")), "ms")


# ---------------- ordering and closed runs ----------------

def test_start_run_writes_run_started_first(log):
    run = started(log)
    first = log.events(run)
    assert [e["type"] for e in first] == ["run_started"] and first[0]["seq"] == 1
    assert log.run_info(run)["ticker"] == "NKE" and log.open_runs() == [run]


def test_first_event_must_be_run_started_and_only_once(log):
    log.create_run("r-20261215-02", "NKE", "short", None, None)
    with pytest.raises(ToolError, match="first event must be run_started"):
        log.append("r-20261215-02", "paused", "controller", {"reason": "user"})
    run = started(log)
    with pytest.raises(ToolError, match="already started"):
        log.append(run, "run_started", "controller", VALID["run_started"][1])


def test_unknown_run_and_bad_start_leave_nothing(log):
    with pytest.raises(ToolError, match="not found"):
        log.append("r-20261215-09", "run_started", "controller", VALID["run_started"][1])
    with pytest.raises(ToolError):
        log.start_run("r-20261215-03", "NKE", "medium", {"calls": 14})
    assert log.run_info("r-20261215-03") is None
    with pytest.raises(ToolError, match="invalid run id"):
        log.create_run("run-1", "NKE", "short", None, None)
    started(log)
    with pytest.raises(ToolError, match="already exists"):
        started(log)


def test_seq_increases_by_one_and_after_filters(log):
    run = started(log)
    for _ in range(5):
        log.append(run, "paused", *VALID["paused"])
    assert [e["seq"] for e in log.events(run)] == [1, 2, 3, 4, 5, 6]
    assert [e["seq"] for e in log.events(run, after=4)] == [5, 6]


@pytest.mark.parametrize("terminal", ["run_finished", "run_failed"])
def test_closed_run_refuses_more_events(log, terminal):
    run = started(log)
    log.append(run, terminal, *VALID[terminal])
    with pytest.raises(ToolError, match="is closed"):
        log.append(run, "paused", *VALID["paused"])
    assert log.open_runs() == []


def test_returned_event_equals_the_stored_event(log):
    run = started(log)
    returned = log.append(run, "report", "sentiment", {"text": "Café [E1]", "stance": {
        "short": "neutral", "medium": "neutral", "long": "neutral"}, "ms": 1.50})
    assert returned == log.events(run)[-1] and returned["actor"] == "news"


def test_rows_are_compact_utf8_json(log):
    run = started(log)
    log.append(run, "interjection", "user", {"kind": "question", "text": "Und die Marge? é"})
    with sqlite3.connect(log.path) as conn:
        stored = conn.execute("SELECT payload FROM events WHERE seq = 2").fetchone()[0]
    assert stored == '{"kind":"question","text":"Und die Marge? é"}'


# ---------------- concurrent writers ----------------

def test_concurrent_threads_never_collide(log):
    run = started(log)
    errors: list[Exception] = []

    def writer():
        try:
            for _ in range(40):
                log.append(run, "paused", *VALID["paused"])
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=writer) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert [e["seq"] for e in log.events(run)] == list(range(1, 322))


WRITER = textwrap.dedent("""
    import sys, time
    from pathlib import Path
    from stockdesk.engine.events import EventLog
    log = EventLog(Path(sys.argv[1]))
    run, count = sys.argv[2], int(sys.argv[3])
    i = 0
    while count < 0 or i < count:
        # the writer's name, its counter and the send time ride in the text: payloads carry only listed keys
        log.append(run, "interjection", "user", {"kind": "question", "text": f"{sys.argv[4]} {i} {time.time()!r}"})
        i += 1
        if len(sys.argv) > 5:
            time.sleep(float(sys.argv[5]))
""")


def writer_process(db, run, count, name, pause=None):
    argv = [sys.executable, "-c", WRITER, str(db), run, str(count), name] + ([str(pause)] if pause else [])
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    return subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_concurrent_processes_never_collide(log):
    run = started(log)
    procs = [writer_process(log.path, run, 60, f"p{n}") for n in range(4)]
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
    got = log.events(run)
    assert [e["seq"] for e in got] == list(range(1, 242))
    for name in ("p0", "p1", "p2", "p3"):   # each writer's own order is kept
        mine = [int(e["payload"]["text"].split()[1]) for e in got[1:] if e["payload"]["text"].split()[0] == name]
        assert mine == list(range(60))


def test_two_processes_cannot_both_close_a_run(log):
    run = started(log)
    script = textwrap.dedent("""
        import sys
        from pathlib import Path
        from stockdesk.common import ToolError
        from stockdesk.engine.events import EventLog
        log = EventLog(Path(sys.argv[1]))
        try:
            log.append(sys.argv[2], "run_finished", "controller",
                       {"calls": 1, "tokens_in": None, "tokens_out": None, "cost_usd": None})
            print("closed")
        except ToolError:
            print("refused")
    """)
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    procs = [subprocess.Popen([sys.executable, "-c", script, str(log.path), run], env=env, stdout=subprocess.PIPE,
                              text=True) for _ in range(6)]
    outcomes = sorted(p.communicate(timeout=60)[0].strip() for p in procs)
    assert outcomes == ["closed"] + ["refused"] * 5
    assert [e["type"] for e in log.events(run)] == ["run_started", "run_finished"]


# ---------------- reopening after a kill ----------------

def test_reopen_after_kill(log):
    run = started(log)
    proc = writer_process(log.path, run, -1, "victim")
    deadline = time.monotonic() + 60
    while len(log.events(run)) < 200 and time.monotonic() < deadline:
        time.sleep(0.01)
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=30)
    assert proc.returncode == -signal.SIGKILL

    reopened = EventLog(log.path)
    with sqlite3.connect(log.path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    got = reopened.events(run)
    assert len(got) >= 200
    assert [e["seq"] for e in got] == list(range(1, len(got) + 1))       # no gaps, no partial rows
    assert reopened.open_runs() == [run]                                  # a restart resumes it
    nxt = reopened.append(run, "resumed", "controller", {"reason": "user"})
    assert nxt["seq"] == len(got) + 1
    reopened.append(run, "run_finished", *VALID["run_finished"])
    assert reopened.open_runs() == []


def test_newer_schema_is_refused(tmp_path):
    path = tmp_path / "stockdesk.db"
    EventLog(path)
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA user_version = {events.SCHEMA_VERSION + 1}")
    with pytest.raises(ToolError, match="newer than this DOJI"):
        EventLog(path)


# ---------------- wake-ups and streaming latency ----------------

def _percentile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))]


def test_follow_misses_nothing_and_streams_under_50ms(log):
    run = started(log)
    received: list[tuple[int, float]] = []
    sent: dict[int, float] = {}
    done = threading.Event()

    def reader():
        for event in log.follow(run, after=1, idle_timeout=5):
            if event is not None:
                received.append((event["seq"], time.perf_counter()))
        done.set()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    n = 300
    for i in range(n):
        t0 = time.perf_counter()
        e = log.append(run, "paused", "controller", {"reason": "user", "ms": i})
        sent[e["seq"]] = t0
        if i % 3 == 0:
            time.sleep(0.002)   # some events arrive while the reader is waiting, some in bursts
    t0 = time.perf_counter()
    final = log.append(run, "run_finished", *VALID["run_finished"])
    sent[final["seq"]] = t0
    assert done.wait(10)
    thread.join()
    assert [s for s, _ in received] == list(range(2, n + 3))              # every event, in order, then it ends
    latencies_ms = [(t - sent[s]) * 1000 for s, t in received]
    p50, p95 = statistics.median(latencies_ms), _percentile(latencies_ms, 0.95)
    print(f"\nin-process streaming latency over {len(latencies_ms)} events: p50 {p50:.2f} ms, p95 {p95:.2f} ms")
    assert p95 < 50


def test_follow_sends_keepalives_when_idle(log):
    run = started(log)
    stream = log.follow(run, after=1, idle_timeout=0.1)
    t0 = time.monotonic()
    assert next(stream) is None and 0.09 <= time.monotonic() - t0 < 1
    log.append(run, "paused", *VALID["paused"])
    assert next(stream)["seq"] == 2


def test_follow_stop_event(log):
    run = started(log)
    stop = threading.Event()
    stop.set()
    assert list(log.follow(run, stop=stop)) == []


def test_follow_sees_another_process_within_a_poll(log):
    run = started(log)
    received: list[tuple[int, float]] = []
    thread_done = threading.Event()

    def reader():
        for event in log.follow(run, after=1, idle_timeout=10):
            if event is not None:
                received.append((float(event["payload"]["text"].split()[2]), time.time()))
            if len(received) == 40:
                break
        thread_done.set()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    proc = writer_process(log.path, run, 40, "remote", pause=0.01)
    _, err = proc.communicate(timeout=60)
    assert proc.returncode == 0, err
    assert thread_done.wait(10)
    thread.join()
    latencies_ms = [(seen - wrote) * 1000 for wrote, seen in received]
    p95 = _percentile(latencies_ms, 0.95)
    print(f"\ncross-process streaming latency over {len(latencies_ms)} events: "
          f"p50 {statistics.median(latencies_ms):.1f} ms, p95 {p95:.1f} ms (poll {log.poll_s * 1000:.0f} ms)")
    assert len(received) == 40 and p95 < 250


# ---------------- store tables ----------------

def test_store_tables_exist(log):
    with sqlite3.connect(log.path) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert conn.execute("PRAGMA user_version").fetchone()[0] == events.SCHEMA_VERSION
    assert {"runs", "events", "verdicts", "alerts", "theories", "graph_nodes", "graph_links", "exposures",
            "scorecard"} <= names


@pytest.mark.parametrize("sql, args", [
    ("INSERT INTO alerts (id, ts, ticker, kind, sev, text, run, sources) VALUES (?,?,?,?,?,?,?,?)",
     ("A1", "t", "NKE", "rumor", "high", "x", "r", '["E1"]')),
    ("INSERT INTO alerts (id, ts, ticker, kind, sev, text, run, sources) VALUES (?,?,?,?,?,?,?,?)",
     ("A1", "t", "NKE", "move", "high", "x", "r", "[]")),
    ("INSERT INTO theories (id, holding, run, trigger, chain_type, chain, effects, direction, impact, watch, "
     "window_days, status, opened) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
     ("T1", "X", "r", "[]", "c", "[]", "[]", "unclear", "not measured", "[]", 30, "open", "t")),
    ("INSERT INTO theories (id, holding, run, trigger, chain_type, chain, effects, direction, impact, watch, "
     "window_days, status, opened) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
     ("T1", "X", "r", '["E1"]', "c", "[]", "[]", "will rise", "not measured", "[]", 30, "open", "t")),
    ("INSERT INTO graph_links (id, src, dst, type, status, source) VALUES (?,?,?,?,?,?)",
     ("L1", "X", "Y", "owns", "approved", "13D")),                              # nodes do not exist
    ("INSERT INTO exposures (ticker, factor, quote, filing, factors_version) VALUES (?,?,?,?,?)",
     ("Y", "weather", "", "10-K", "v1")),
    ("INSERT INTO scorecard (chain_type, hits, total, updated) VALUES (?,?,?,?)", ("c", 5, 3, "t")),
])
def test_store_constraints_fail_closed(log, sql, args):
    with log._conn() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql, args)


def test_graph_link_rules(log):
    with log._conn() as conn:
        conn.executemany("INSERT INTO graph_nodes (id, label, grp) VALUES (?,?,?)",
                         [("X", "X Corp", "company"), ("Y", "Y Fert", "company")])
        insert = "INSERT INTO graph_links (id, src, dst, type, status, source) VALUES (?,?,?,?,?,?)"
        conn.execute(insert, ("L1", "X", "Y", "owns", "approved", "SC 13D 2026-03-02"))
        conn.execute(insert, ("L2", "Y", "X", "sells_to", "unsourced", None))
        for args in [("L3", "X", "Y", "owns", "approved", None),       # approved needs a source
                     ("L4", "X", "X", "owns", "user_claim", None),     # no self-links
                     ("L5", "X", "Y", "likes", "user_claim", None)]:   # fixed link types
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(insert, args)


def test_alerts_need_real_sources(log, run_id):
    eid = common.write_evidence(run_id, tool="t.py", fact="Move vs SPY", value=2.4, unit="z", period="2026-12-14",
                                source="fixture", url="", locator="x", source_tier="T2")["id"]
    alert = log.add_alert("A-20261215-01", "NKE", "move", "high", "Big move, cause unexplained", run_id, [eid])
    assert alert["sources"] == [eid] and alert["read"] is False and alert["chain"] == []
    assert log.mark_alert_read("A-20261215-01") and log.alerts()[0]["read"] is True
    with pytest.raises(ToolError, match="at least one source"):
        log.add_alert("A-20261215-02", "NKE", "move", "high", "x", run_id, [])
    with pytest.raises(ToolError, match="not in run"):
        log.add_alert("A-20261215-02", "NKE", "move", "high", "x", run_id, ["E999"])
    with pytest.raises(ToolError, match="refused"):
        log.add_alert("A-20261215-02", "NKE", "rumor", "high", "x", run_id, [eid])


def _fill_store(log, run_id):
    eid = common.write_evidence(run_id, tool="t.py", fact="Move", value=1.0, unit="z", period="2026-12-14",
                                source="fixture", url="", locator="x", source_tier="T2")["id"]
    log.add_alert("A1", "NKE", "move", "low", "x", run_id, [eid])
    with log._conn() as conn:
        conn.executemany("INSERT INTO graph_nodes (id, label, grp) VALUES (?,?,?)",
                         [("X", "X", "company"), ("Y", "Y", "company")])
        conn.execute("INSERT INTO graph_links (id, src, dst, type, status, source) VALUES "
                     "('L1','X','Y','owns','approved','13D')")
        conn.execute("INSERT INTO theories (id, holding, run, trigger, chain_type, chain, effects, direction, impact, "
                     "watch, window_days, status, opened) VALUES ('T1','X','r','[\"E1\"]','c','[]','[]','unclear',"
                     "'not measured','[]',30,'open','t')")
        conn.execute("INSERT INTO exposures (ticker, factor, quote, filing, factors_version) "
                     "VALUES ('Y','weather','Weather matters.','10-K','v1')")
        conn.execute("INSERT INTO scorecard (chain_type, hits, total, updated) VALUES ('c', 1, 2, 't')")


STORE = ("alerts", "theories", "graph_nodes", "graph_links", "exposures", "scorecard")


def _counts(log):
    with log._conn() as conn:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in STORE + ("runs", "verdicts")}


def test_purge_run_is_run_only(log, run_id):
    run, other = started(log), started(log, "r-20261215-02")
    log.save_verdict(run, "NKE", None, None, None, {"x": 1})
    _fill_store(log, run_id)
    assert log.purge(run) == 1
    assert log.events(run) == [] and log.run_info(run) is None and log.verdicts() == []
    assert len(log.events(other)) == 1
    assert all(_counts(log)[t] >= 1 for t in STORE)


def test_purge_all_deletes_everything(log, run_id):
    run = started(log)
    log.save_verdict(run, "NKE", None, None, None, {"x": 1})
    _fill_store(log, run_id)
    assert log.purge() == 1
    assert _counts(log) == {t: 0 for t in STORE + ("runs", "verdicts")}


def test_shared_follows_the_home(monkeypatch, tmp_path):
    a = events.shared()
    assert a is events.shared() and a.path == common.home() / "stockdesk.db"
    monkeypatch.setenv("STOCKDESK_HOME", str(tmp_path / "other"))
    assert events.shared().path == tmp_path / "other" / "stockdesk.db"
