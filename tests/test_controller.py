"""B5 gate: the run controller. A full scripted run gives the expected card; kill-and-resume at every event gives the
same card; replay is byte-identical; caps; the fetch budget (partial, background, sealed); commands; rate limits."""
from __future__ import annotations

import json
import re
import threading
import time

import pytest

from controller_world import (EXPECTED_CARD, LEDGER, Crash, CrashLog, fake_run_one, ids_by_fact, normalized,
                              script, start, write)
from stockdesk import common
from stockdesk.engine import adapters, connectors, events
from stockdesk.engine import controller as ctl


def types(run):
    return [e["type"] for e in events.EventLog().events(run)]


def payloads(run, type_):
    return [e["payload"] for e in events.EventLog().events(run) if e["type"] == type_]


def card(c):
    return ctl.render_card(c.run, c.ticker, c.result["verdict"])


# ---------------- the full scripted run ----------------

def test_a_full_scripted_run_produces_the_expected_card(monkeypatch):
    c = start(monkeypatch)
    assert c.run_all() == {"status": "finished", "verdict": c.result["verdict"]}
    assert card(c) == EXPECTED_CARD.format(run=c.run, **ids_by_fact(c.run))
    t = types(c.run)
    assert t[0] == "run_started" and t[-1] == "run_finished" and t[-2] == "verdict"
    assert t.count("fetch_done") == 7 and t.count("report") == 3 and t.count("question") == 1
    assert t.count("model_call") == 12     # 6 calls, each a start and an end event
    started = payloads(c.run, "run_started")[0]
    assert started["caps"] == {"calls": 14, "core": 8, "repair": 5, "verdict_retry": 1, "rounds": 2, "human": 3}
    done = payloads(c.run, "run_finished")[0]
    assert done["calls"] == 6 and done["cost_usd"] is None
    assert set(done["ms_by_step"]) >= {"fetch", "round1", "round2", "verdict"}
    news_check = [p for p in payloads(c.run, "verification") if p["role"] == "news"][0]
    assert news_check["crosschecks"] == [{"news_cite": ids_by_fact(c.run)["news"], "filing": "found",
                                          "move": {"label": "CONFIRMED", "z": 2.41},
                                          "note": news_check["crosschecks"][0]["note"]}]
    assert events.EventLog().verdicts("NKE")[0]["verdict"] == c.result["verdict"]


def test_every_event_is_valid_and_analysts_see_only_their_lane(monkeypatch):
    c = start(monkeypatch)
    c.run_all()
    for e in events.EventLog().events(c.run):
        events.validate(e["type"], e["actor"], e["payload"])
    ids = ids_by_fact(c.run)
    calls = {(x["role"], x["step"]): x["user"] for x in c.adapter.calls}

    def has(role, key):
        return re.search(rf"\b{ids[key]}\b", calls[(role, "round1")]) is not None
    assert has("fundamental", "rev") and not has("fundamental", "rsi") and not has("fundamental", "news")
    assert has("technical", "rsi") and not has("technical", "rev") and not has("technical", "news")
    assert has("news", "news") and not has("news", "rev") and not has("news", "rsi")
    for user in calls.values():
        assert "http" not in user and "loc" not in user.split("CONNECTORS")[1]   # compact: no URLs or locators


# ---------------- kill and resume ----------------

def test_kill_and_resume_at_every_event_gives_the_same_card(monkeypatch):
    base = start(monkeypatch)
    base.run_all()
    expected = normalized(base.run, card(base))
    total = len(events.EventLog().events(base.run))
    fetch_end = types(base.run).index("model_call")   # run_started + every fetch_done come first
    checked = 0
    for n in range(fetch_end, total):
        crashed = start(monkeypatch, log=CrashLog(after=10 ** 6))
        crashed.log.left = n - len(events.EventLog().events(crashed.run))
        with pytest.raises(Crash):
            crashed.run_all()
        assert len(events.EventLog().events(crashed.run)) == n
        resumed = ctl.Controller.resume(crashed.run, log=events.EventLog(),
                                        adapter=adapters.ScriptedAdapter(script=script()), sleep=lambda s: None)
        assert resumed.run_all()["status"] == "finished", (n, resumed.result)
        assert normalized(resumed.run, card(resumed)) == expected, n
        assert types(resumed.run).count("run_finished") == 1
        checked += 1
    assert checked == total - fetch_end >= 15


def test_resume_reuses_recorded_replies_and_never_asks_twice(monkeypatch):
    crashed = start(monkeypatch, log=CrashLog(after=10 ** 6))
    crashed.log.left = 14 - len(events.EventLog().events(crashed.run))
    with pytest.raises(Crash):
        crashed.run_all()
    recorded = {r["id"] for r in ctl.Calls.read(crashed.run)}
    fresh = adapters.ScriptedAdapter(script=script())
    ctl.Controller.resume(crashed.run, log=events.EventLog(), adapter=fresh).run_all()
    asked = {f"{x['role']}:{x['step']}" for x in fresh.calls}
    assert any(r.startswith("round1/") for r in recorded)
    for rid in recorded:
        role = {"round1/fundamental": "fundamental:round1", "round1/technical": "technical:round1",
                "round1/news": "news:round1"}.get(rid)
        if role:
            assert role not in asked
    assert len(ctl.Calls.read(crashed.run)) == payloads(crashed.run, "run_finished")[0]["calls"]


def test_a_closed_run_cannot_be_resumed(monkeypatch):
    c = start(monkeypatch)
    c.run_all()
    with pytest.raises(common.ToolError, match="already closed"):
        ctl.Controller.resume(c.run, log=events.EventLog(), adapter=adapters.ScriptedAdapter())


def test_a_crash_during_the_fetch_phase_fetches_the_rest_on_resume(monkeypatch):
    crashed = start(monkeypatch, log=CrashLog(after=10 ** 6))
    crashed.log.left = 3
    with pytest.raises(Crash):
        crashed.run_all()
    got = {p["connector"] for p in payloads(crashed.run, "fetch_done")}
    assert 0 < len(got) < 7
    resumed = ctl.Controller.resume(crashed.run, log=events.EventLog(), adapter=adapters.ScriptedAdapter(script=script()))
    assert resumed.run_all()["status"] == "finished"
    assert {p["connector"] for p in payloads(crashed.run, "fetch_done")} == set(LEDGER)


# ---------------- replay ----------------

def test_replay_is_byte_identical_offline(monkeypatch):
    c = start(monkeypatch)
    c.run_all()
    monkeypatch.setattr(connectors, "run_one", lambda *a: pytest.fail("replay must not fetch"))
    r = ctl.Controller.replay(c.run, log=events.EventLog())
    assert r.adapter is None and r.run_all()["status"] == "finished"
    log = events.EventLog()
    assert ctl.canonical_stream(log.events(r.run)) == ctl.canonical_stream(log.events(c.run))
    assert card(r).replace(r.run, "RUN") == card(c).replace(c.run, "RUN")
    replayed_again = ctl.Controller.replay(r.run, log=log)   # a replay records its replies too
    replayed_again.run_all()
    assert ctl.canonical_stream(log.events(replayed_again.run)) == ctl.canonical_stream(log.events(c.run))


def busy_script():
    """A run with a repair, a redirect, a rate-limit pause, a verdict retry and a person's question."""
    def tech_redirect(user):
        return json.dumps({"redirect": "fundamental"})

    def fund_answer(user):
        rev = __import__("controller_world").idof(user, "Revenue")
        from controller_world import Q, fact
        return json.dumps({"claims": [fact("Revenue in the quarter was", "12.40B", "USD", "revenue", Q, rev)]})

    from controller_world import chief_verdict, technical_r1
    return script(technical__round1=["not json at all"], technical__repair=[technical_r1], technical__round2=[tech_redirect], fundamental__round2=[fund_answer],
                  chief__verdict=[adapters.AdapterError("rate_limited", "slow down", 30), "{\"horizons\": 1}",
                                  chief_verdict])


def test_replay_of_a_busy_run_is_byte_identical(monkeypatch):
    c = start(monkeypatch, sc=busy_script())
    c.command("ask", "Is revenue really 99B?", None)
    assert c.run_all()["status"] == "finished", c.result
    t = types(c.run)
    assert "paused" in t and "resumed" in t and "interjection" in t
    assert any(p.get("redirect") == "fundamental" for p in payloads(c.run, "answer"))
    assert [p["step"] for p in payloads(c.run, "model_call")].count("repair") == 2
    r = ctl.Controller.replay(c.run, log=events.EventLog())
    assert r.run_all()["status"] == "finished", r.result
    log = events.EventLog()
    assert ctl.canonical_stream(log.events(r.run)) == ctl.canonical_stream(log.events(c.run))


def test_replay_refuses_open_and_killed_runs(monkeypatch):
    c = start(monkeypatch)
    with pytest.raises(common.ToolError, match="not closed"):
        ctl.Controller.replay(c.run, log=events.EventLog())
    c.command("kill")
    with pytest.raises(common.ToolError, match="killed"):
        ctl.Controller.replay(c.run, log=events.EventLog())


def test_replay_that_diverges_fails_closed(monkeypatch):
    c = start(monkeypatch)
    c.run_all()
    path = common.evidence_root() / c.run / ctl.CALLS_FILE
    lines = path.read_text().splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n")   # the verdict reply is lost
    r = ctl.Controller.replay(c.run, log=events.EventLog(), wait_s=0.5)
    assert r.run_all()["error"] == "replay_diverged"
    assert types(r.run)[-1] == "run_failed"


# ---------------- caps ----------------

def bad(user):
    return "this is not JSON"


def test_repair_pool_of_five_is_shared_and_handed_out_in_a_fixed_order(monkeypatch):
    from controller_world import idof

    def three_questions(user):
        return json.dumps({"questions": [{"target": t, "question": f"Question for {t}?", "cites": []}
                                         for t in ("technical", "fundamental", "news")]})
    sc = script(fundamental__round1=[bad], technical__round1=[bad], news__round1=[bad],
                fundamental__repair=[bad], technical__repair=[bad], news__repair=[bad],
                chief__round2=[bad], chief__repair=[three_questions],
                technical__round2=[bad], fundamental__round2=[bad], news__round2=[bad])
    c = start(monkeypatch, sc=sc)
    c.run_all()
    steps = [(e["actor"], e["payload"]["purpose"]) for e in events.EventLog().events(c.run)
             if e["type"] == "model_call" and "ms" in e["payload"]]
    assert [s for s in steps if s[1] == "repair"].__len__() == 5
    assert payloads(c.run, "cap_hit") == [{"cap": "repair", "value": 5}]
    assert c.used == {"core": 7, "repair": 5, "verdict_retry": 0, "human": 0}
    assert len(steps) <= 14 and c.result == {"status": "failed", "error": "no_data",
                                               "detail": c.result["detail"]}   # no PASS-verified proofs at all


def test_verdict_retry_once_then_fail_closed(monkeypatch):
    c = start(monkeypatch, sc=script(chief__verdict=["{}"]))
    assert c.run_all()["error"] == "bad_output"
    assert payloads(c.run, "run_failed")[0]["detail"] == ctl.VERDICT_FAILED
    verdict_calls = [p for p in payloads(c.run, "model_call") if p["step"] == "verdict" and "ms" in p]
    assert len(verdict_calls) == 2 and c.used["verdict_retry"] == 1
    assert "verdict" not in types(c.run)


def test_human_pool_of_three(monkeypatch):
    c = start(monkeypatch)
    for n in range(4):
        c.command("ask", f"Question number {n}?", "chief")
    c.run_all()
    asked = payloads(c.run, "interjection")
    assert len(asked) == 4 and [p.get("note", False) for p in asked] == [False, False, False, True]
    assert {"cap": "human", "value": 3} in payloads(c.run, "cap_hit")
    assert len([p for p in payloads(c.run, "model_call") if p["step"] == "human" and "ms" in p]) == 3
    assert c.used["core"] == 6   # people's questions never touch the 14-call budget


def test_core_keeps_one_call_for_the_verdict_and_redirects_wait_for_room(monkeypatch):
    from controller_world import idof

    def three(user):
        sma = idof(user, "SMA200")
        return json.dumps({"questions": [{"target": "technical", "question": f"Q{n}?", "cites": [sma]}
                                         for n in range(3)]})
    sc = script(chief__round2=[three], technical__round2=[lambda u: json.dumps({"redirect": "news"})])
    c = start(monkeypatch, sc=sc)
    assert c.run_all()["status"] == "finished"
    assert {"cap": "calls", "value": 8} in payloads(c.run, "cap_hit")
    assert c.used["core"] == 8 and "verdict" in types(c.run)


def test_a_second_redirect_hits_the_rounds_cap(monkeypatch):
    sc = script(technical__round2=[lambda u: json.dumps({"redirect": "news"})],
                news__round2=[lambda u: json.dumps({"redirect": "technical"})])
    c = start(monkeypatch, sc=sc)
    c.run_all()
    assert {"cap": "rounds", "value": 2} in payloads(c.run, "cap_hit")


def test_a_token_cap_stop_is_a_cap_hit_and_gets_a_repair(monkeypatch):
    from controller_world import technical_r1
    stop = adapters.AdapterError("bad_output", "output hit the 1500-token cap before finishing")
    c = start(monkeypatch, sc=script(technical__round1=[stop], technical__repair=[technical_r1]))
    assert c.run_all()["status"] == "finished"
    assert {"cap": "tokens", "value": 1500} in payloads(c.run, "cap_hit")
    assert c.result["verdict"]["headline"] == "Medium term: bullish (high confidence)"


# ---------------- the fetch budget ----------------

def test_a_slow_connector_is_partial_and_never_blocks_the_run(monkeypatch):
    gate, finished = threading.Event(), threading.Event()
    late_ids = []

    def slow(run, ticker, name):
        ids = write(run, name, LEDGER["precedent"][:2])
        gate.wait(10)
        late = write(run, name, LEDGER["precedent"][2:])          # after the seal: a private copy, never the run
        late_ids.extend(late)
        common.cache_put("test:slow-precedent", {"done": True})   # the cache still fills
        finished.set()
        return connectors.Result(name, "ok", ids + late, None, 1.0)

    spec = dict(LEDGER, precedent=slow)
    t0 = time.perf_counter()
    c = start(monkeypatch, spec=spec, budget_s=0.4)
    assert c.run_all()["status"] == "finished"
    assert time.perf_counter() - t0 < 5 and not finished.is_set()
    partial = [p for p in payloads(c.run, "fetch_done") if p["connector"] == "precedent"]
    assert len(partial) == 1 and partial[0]["status"] == "partial" and len(partial[0]["entries"]) == 2
    assert partial[0]["detail"].startswith("fetch budget 0.4 s reached; 2 entries written by then")
    before = {e["id"] for e in common.list_evidence(c.run)}
    gate.set()
    assert c.wait_background(5) == [] and finished.is_set()
    assert {e["id"] for e in common.list_evidence(c.run)} == before   # nothing late reached the run
    assert late_ids and common.cache_get("test:slow-precedent") is not None
    assert not any((common.cache_root() / "late").glob("*"))           # the private copy is gone
    assert all(eid in before for eid in (x["id"] for x in partial[0]["entries"]))


def test_fast_connectors_do_not_wait_for_the_budget(monkeypatch):
    c = start(monkeypatch, budget_s=30)
    t0 = time.perf_counter()
    c.run_all()
    assert time.perf_counter() - t0 < 5
    assert c.background == [] and all(p["status"] != "partial" for p in payloads(c.run, "fetch_done"))


# ---------------- commands ----------------

def test_pause_and_resume_at_a_step_boundary(monkeypatch):
    c = start(monkeypatch)
    c.command("pause")
    threading.Timer(0.2, lambda: c.command("resume")).start()
    assert c.run_all()["status"] == "finished"
    t = types(c.run)
    assert t.index("paused") < t.index("resumed") < t.index("report")


def test_verdict_now_before_verification_is_noted_then_skips_round_two(monkeypatch):
    c = start(monkeypatch)
    c.command("verdict_now")
    assert c.run_all()["status"] == "finished"
    note = payloads(c.run, "interjection")[0]
    assert note == {"kind": "command", "text": "verdict_now", "command": "verdict_now", "note": True}
    assert "question" not in types(c.run)


def test_kill_is_immediate(monkeypatch):
    slow = adapters.ScriptedAdapter(script=script(), delay_s=2)
    c = start(monkeypatch, adapter=slow)
    threading.Timer(0.3, lambda: c.command("kill")).start()
    t0 = time.perf_counter()
    assert c.run_all() == {"status": "aborted"}
    assert time.perf_counter() - t0 < 1.5
    assert types(c.run)[-2:] == ["interjection", "run_failed"]
    assert payloads(c.run, "run_failed")[0] == {"error": "aborted", "detail": "killed by the user"}


def test_unknown_commands_and_empty_questions_are_refused(monkeypatch):
    c = start(monkeypatch)
    with pytest.raises(common.ToolError):
        c.command("sell")
    with pytest.raises(common.ToolError):
        c.command("ask", "  ")


# ---------------- rate limits ----------------

def test_a_short_rate_limit_pauses_and_resumes_once_on_its_own(monkeypatch):
    from controller_world import news_r1
    slept = []
    sc = script(news__round1=[adapters.AdapterError("rate_limited", "429", 30), news_r1])
    c = start(monkeypatch, sc=sc)
    c._sleep_fn = slept.append
    assert c.run_all()["status"] == "finished"
    assert payloads(c.run, "paused") == [{"reason": "rate_limited", "retry_after_s": 30}]
    assert payloads(c.run, "resumed") == [{"reason": "rate_limited"}] and slept == [30]


def test_a_long_rate_limit_waits_for_the_user(monkeypatch):
    from controller_world import news_r1
    sc = script(news__round1=[adapters.AdapterError("rate_limited", "429", 600), news_r1])
    c = start(monkeypatch, sc=sc)
    threading.Timer(0.3, lambda: c.command("resume")).start()
    assert c.run_all()["status"] == "finished"
    assert payloads(c.run, "paused") == [{"reason": "rate_limited", "retry_after_s": 600}]
    assert payloads(c.run, "resumed") == [{"reason": "user"}]


def test_missing_credentials_fail_the_run_typed(monkeypatch):
    c = start(monkeypatch, sc=script(fundamental__round1=[adapters.AdapterError("auth_missing", "no key")]))
    assert c.run_all()["error"] == "auth_missing"


# ---------------- stale data ----------------

def test_stale_evidence_fails_closed_before_the_verdict(monkeypatch):
    monkeypatch.setattr(ctl, "STALE_AFTER_S", -1)
    c = start(monkeypatch)
    assert c.run_all()["error"] == "stale_data"
    assert "verdict" not in types(c.run)
    assert not [p for p in payloads(c.run, "model_call") if p["step"] == "verdict"]
