"""Connectors (BUILD_PLAN B3): the data tools wrapped as in-process connectors, run in parallel, each reporting
through `fetch_done` events (EVENTS.md) that are split so no payload passes 20 kB.

Every connector is a tool module with main(argv) -> (run, evidence_ids, data). Its typed error becomes the event's
status: no_data -> "no_data", any other code -> "failed", with the code first in `detail`. An unexpected exception
is "failed" with "source_unavailable: internal error ..." (fail closed: never partial data shown as complete).

Rate limits hold across threads and processes: SEC and GDELT requests are paced per host by common._pace (a
locked timestamp file), and Yahoo calls are serialised by common._YAHOO_LOCK.
"""
from __future__ import annotations

import importlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable

from .. import common
from ..common import ToolError
from . import events


@dataclass(frozen=True)
class Connector:
    name: str
    module: str
    args: Callable[[str], list[str]]
    sources: str


CONNECTORS: dict[str, Connector] = {c.name: c for c in (
    Connector("fund", "fund", lambda t: [t, "--quarters", "12"], "SEC companyfacts + submissions"),
    Connector("tech", "tech", lambda t: [t, "--lookback", "2y"], "Yahoo via yfinance"),
    Connector("news", "news", lambda t: ["--ticker", t, "--days", "90"], "GDELT DOC 2.0"),
    Connector("move", "move", lambda t: [t], "SEC 8-K + Yahoo"),
    Connector("precedent", "precedent", lambda t: [t, "--from-8k"], "SEC 8-K item 2.02 + Yahoo"),
    Connector("deals", "deals", lambda t: [t], "SEC 13D/13G + 8-K 1.01/2.01"),
    Connector("filings", "filings", lambda t: [t], "SEC 10-K primary document"),
)}
DEFAULT = tuple(CONNECTORS)
CHUNK_BUDGET = events.MAX_PAYLOAD - 1500   # room for connector, status, detail and ms around the entries


@dataclass
class Result:
    connector: str
    status: str            # ok | no_data | failed
    ids: list[str]
    detail: str | None
    ms: float
    data: dict[str, Any] | None = None


def run_one(run: str, ticker: str, name: str) -> Result:
    """One connector, timed. Never raises for a data problem: the status says what happened."""
    connector = CONNECTORS.get(name)
    if connector is None:
        raise ToolError("bad_input", f"unknown connector {name!r} (known: {', '.join(CONNECTORS)})")
    module = importlib.import_module(f"stockdesk.{connector.module}")
    t0 = time.perf_counter()
    try:
        _run, ids, data = module.main(connector.args(ticker) + ["--run", run])
        status, detail = "ok", None
    except ToolError as exc:
        ids, data = [], None
        status = "no_data" if exc.code == "no_data" else "failed"
        detail = f"{exc.code}: {exc.detail}"
    except Exception as exc:   # a bug or an unexpected source shape: fail closed, typed
        ids, data = [], None
        status, detail = "failed", f"source_unavailable: internal error {type(exc).__name__}"
    return Result(name, status, list(ids), detail, round((time.perf_counter() - t0) * 1000, 1), data)


def payloads(run: str, result: Result) -> list[dict[str, Any]]:
    """The fetch_done payloads for one result: entries projected onto the contract and split under 20 kB.
    A result with no entries is one payload with entries []."""
    base: dict[str, Any] = {"connector": result.connector, "status": result.status}
    if result.detail:
        base["detail"] = result.detail[:events.MAX_STRING]
    base["ms"] = result.ms
    entries = []
    for eid in result.ids:
        entry = common.read_evidence(run, eid)
        if entry is None:
            raise ToolError("bad_output", f"{result.connector} reported {eid}, which is not in run {run}")
        entries.append(events.fetch_entry(entry))
    if not entries:
        return [dict(base, entries=[])]
    out: list[dict[str, Any]] = []
    chunk: list[dict[str, Any]] = []
    size = 0
    for entry in entries:
        n = len(events.encode(entry).encode("utf-8")) + 1
        if n > CHUNK_BUDGET:
            raise ToolError("bad_output", f"{entry['id']} alone is larger than a fetch_done payload allows")
        if chunk and size + n > CHUNK_BUDGET:
            out.append(dict(base, entries=chunk))
            chunk, size = [], 0
        chunk.append(entry)
        size += n
    out.append(dict(base, entries=chunk))
    return out


def fetch_all(log: events.EventLog, run: str, ticker: str, names: tuple[str, ...] | list[str] = DEFAULT,
              workers: int | None = None) -> dict[str, Result]:
    """Run the connectors in parallel and append each one's fetch_done events as it finishes. Returns results by
    name. The event log serialises appends, so events from different connectors never interleave mid-result."""
    names = list(dict.fromkeys(names))
    for name in names:
        if name not in CONNECTORS:
            raise ToolError("bad_input", f"unknown connector {name!r} (known: {', '.join(CONNECTORS)})")
    results: dict[str, Result] = {}
    lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=workers or len(names) or 1, thread_name_prefix="connector") as pool:
        futures = {pool.submit(run_one, run, ticker, name): name for name in names}
        for future in as_completed(futures):
            result = future.result()
            with lock:   # one connector's chunks stay together in the log
                for payload in payloads(run, result):
                    log.append(run, "fetch_done", "controller", payload)
            results[result.connector] = result
    return results
