"""The fetch budget (Karan, 16 Dec; DECISIONS A31): connectors.fetch_within, the ledger seal in common, the
"partial" fetch_done status and atomic multi-event appends. The run-level test is in test_controller.py."""
from __future__ import annotations

import threading
import time

import pytest

from stockdesk import common
from stockdesk.common import ToolError
from stockdesk.engine import connectors, events


def entry(run, fact):
    return common.write_evidence(run, tool="x.py", fact=fact, value=1, unit="x", period="2026-12-01", source="s",
                                 url="", locator="l", source_tier="T2")


def test_fetch_within_reports_each_connector_and_seals_the_slow_one(run_id, monkeypatch):
    gate, done = threading.Event(), threading.Event()

    def run_one(run, ticker, name):
        if name == "fund":
            return connectors.Result(name, "ok", [entry(run, "fast")["id"]], None, 1.0)
        first = entry(run, "slow 1")["id"]
        gate.wait(10)
        late = entry(run, "slow 2")["id"]
        done.set()
        return connectors.Result(name, "ok", [first, late], None, 1.0)
    monkeypatch.setattr(connectors, "run_one", run_one)
    seen = []
    t0 = time.perf_counter()
    got = connectors.fetch_within(run_id, "NKE", ["fund", "deals"], budget_s=0.3, report=seen.append)
    assert 0.3 <= time.perf_counter() - t0 < 2
    assert [r.connector for r in seen] == ["fund", "deals"]
    assert got.results["fund"].status == "ok" and got.results["deals"].status == "partial"
    assert len(got.results["deals"].ids) == 1 and got.results["deals"].detail == connectors.partial_detail(0.3, 1)
    gate.set()
    got.background[0].join(5)
    assert done.is_set() and sorted(e["fact"] for e in common.list_evidence(run_id)) == ["fast", "slow 1"]


def test_a_partial_result_becomes_a_valid_fetch_done_event(run_id):
    ids = [entry(run_id, "a")["id"]]
    payload = connectors.payloads(run_id, connectors.Result("precedent", "partial", ids,
                                                            connectors.partial_detail(20, 1), 20000.0))[0]
    events.validate("fetch_done", "controller", payload)
    assert payload["status"] == "partial" and payload["detail"].startswith("fetch budget 20 s reached; 1 entry")


def test_fetch_within_returns_as_soon_as_everything_is_done(run_id, monkeypatch):
    monkeypatch.setattr(connectors, "run_one", lambda run, t, n: connectors.Result(n, "no_data", [], "no_data: x", 1.0))
    t0 = time.perf_counter()
    got = connectors.fetch_within(run_id, "NKE", list(connectors.DEFAULT), budget_s=30)
    assert time.perf_counter() - t0 < 2 and got.background == [] and len(got.results) == 7


def test_unknown_connectors_are_refused(run_id):
    with pytest.raises(ToolError, match="unknown connector"):
        connectors.fetch_within(run_id, "NKE", ["horoscope"])


def test_append_many_is_all_or_nothing(tmp_path):
    log = events.EventLog(tmp_path / "e.db")
    log.start_run("r-20261216-01", "NKE", "medium", {"calls": 14, "core": 8, "repair": 5, "verdict_retry": 1,
                                                      "rounds": 2, "human": 3})
    good = {"connector": "fund", "status": "ok", "entries": []}
    with pytest.raises(ToolError):
        log.append_many("r-20261216-01", [("fetch_done", "controller", good),
                                          ("fetch_done", "controller", dict(good, status="maybe"))])
    assert [e["type"] for e in log.events("r-20261216-01")] == ["run_started"]
    out = log.append_many("r-20261216-01", [("fetch_done", "controller", good)] * 2)
    assert [e["seq"] for e in out] == [2, 3]


def test_a_sealed_thread_reads_its_own_late_entries_and_derives_from_them(run_id):
    tap_box, wrote, go = {}, threading.Event(), threading.Event()
    out = {}

    def connector():
        with common.ledger_tap(run_id) as tap:
            tap_box["tap"] = tap
            first = common.write_evidence(run_id, tool="x.py", fact="a", value=1, unit="x", period="2026-12-01",
                                          source="s", url="", locator="l", source_tier="T2")
            wrote.set()
            go.wait(5)
            late = common.write_evidence(run_id, tool="x.py", fact="b", value=2, unit="x", period="2026-12-01",
                                         source="s", url="", locator="l", source_tier="T2")
            derived = common.write_evidence(run_id, tool="x.py", fact="c", value=3, unit="x", period="2026-12-01",
                                            source="s", url="", locator="l", derived_from=[first["id"], late["id"]])
            out.update(first=first["id"], late=late["id"], derived=derived, seen=common.read_evidence(run_id, late["id"]))

    t = threading.Thread(target=connector)
    t.start()
    wrote.wait(5)
    assert common.seal_tap(tap_box["tap"]) == ["E1"]
    go.set()
    t.join(5)
    assert out["seen"]["fact"] == "b" and out["derived"]["source_tier"] == "T2"
    assert [e["id"] for e in common.list_evidence(run_id)] == ["E1"]


def test_the_budget_must_be_positive(run_id):
    with pytest.raises(common.ToolError, match="positive"):
        connectors.fetch_within(run_id, "NKE", ["fund"], budget_s=0)
