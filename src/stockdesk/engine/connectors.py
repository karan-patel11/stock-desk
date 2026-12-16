"""Connectors (BUILD_PLAN B3): the data tools wrapped as in-process connectors, run in parallel, each reporting
through `fetch_done` events (EVENTS.md) that are split so no payload passes 20 kB.

Every connector is a tool module with main(argv) -> (run, evidence_ids, data). Its typed error becomes the event's
status: no_data -> "no_data", any other code -> "failed", with the code first in `detail`. An unexpected exception
is "failed" with "source_unavailable: internal error ..." (fail closed: never partial data shown as complete).

The fetch phase has a time budget (fetch_within, Karan 16 Dec). A connector still running when it ends is reported as
"partial" with the entries it had written by then. It keeps running on its own thread to fill the cache, but its
thread is sealed (common.seal_tap): nothing it writes afterwards reaches the run, and the run never waits for it.

Rate limits hold across threads and processes: SEC and GDELT requests are paced per host by common._pace (a
locked timestamp file), and Yahoo calls are serialised by common._YAHOO_LOCK.
"""
from __future__ import annotations

import importlib
import queue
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
    Connector("move", "move", lambda t: [t, "--sessions", "60"], "SEC 8-K + Yahoo"),   # about news's 90 days
    Connector("precedent", "precedent", lambda t: [t, "--from-8k"], "SEC 8-K item 2.02 + Yahoo"),
    Connector("deals", "deals", lambda t: [t], "SEC 13D/13G + 8-K 1.01/2.01"),
    Connector("filings", "filings", lambda t: [t], "SEC 10-K primary document"),
)}
DEFAULT = tuple(CONNECTORS)
# Fetch budget, proposed from measured timings (live, 16 Dec, AAPL JPM NKE MSFT XOM, all 7 connectors in parallel):
# warm cache, every connector at most 3.4 s; cold cache, at most 6.1 s except a first deep-history fetch (JPM
# precedent 23.9 s, JPM deals 45.3 s) and GDELT answering 429 (news failed after 12-15 s). 20 s covers every warm run
# and every ordinary cold one with headroom; only a first-ever deep fetch is cut short, and it finishes in the
# background so the next run is warm.
FETCH_BUDGET_S = 20.0
CHUNK_BUDGET = events.MAX_PAYLOAD - 1500   # room for connector, status, detail and ms around the entries


@dataclass
class Result:
    connector: str
    status: str            # ok | no_data | failed | partial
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


@dataclass
class Fetch:
    """What fetch_within returns: results by connector, and the threads of connectors still running (partial)."""
    results: dict[str, Result]
    background: list[threading.Thread]
    ms: float


def partial_detail(budget_s: float, n: int) -> str:
    return (f"fetch budget {budget_s:g} s reached; {n} entr{'y' if n == 1 else 'ies'} written by then; still fetching "
            "in the background to fill the cache (nothing it finds later is used in this run)")


def fetch_within(run: str, ticker: str, names: tuple[str, ...] | list[str] = DEFAULT,
                 budget_s: float = FETCH_BUDGET_S,
                 report: Callable[[Result], None] | None = None) -> Fetch:
    """Run the connectors in parallel, each on its own daemon thread, for at most budget_s seconds.

    `report(result)` is called on this thread as each connector finishes (in finishing order), then, when the
    budget ends, once per connector still running, with status "partial" and the IDs it wrote to the run's ledger
    by then. Those connectors are sealed and keep running: they fill the cache for the next run, and nothing they
    write reaches this run. Returns at once when every connector has finished."""
    names = list(dict.fromkeys(names))
    for name in names:
        if name not in CONNECTORS:
            raise ToolError("bad_input", f"unknown connector {name!r} (known: {', '.join(CONNECTORS)})")
    if not budget_s > 0:
        raise ToolError("bad_input", "the fetch budget must be a positive number of seconds")
    done: queue.Queue[Result] = queue.Queue()
    lock = threading.Lock()
    claimed: set[str] = set()
    taps: dict[str, common.LedgerTap] = {}
    tapped = threading.Condition(lock)
    t0 = time.perf_counter()

    def work(name: str) -> None:
        with common.ledger_tap(run) as tap:
            with tapped:
                taps[name] = tap
                tapped.notify_all()
            result = run_one(run, ticker, name)
            with lock:
                if name not in claimed:
                    claimed.add(name)
                    done.put(result)
                    return
        common.log(f"{name}: finished in the background after {result.ms / 1000:.1f} s ({result.status}); "
                   f"cache filled, run {run} not changed")

    threads = {name: threading.Thread(target=work, args=(name,), name=f"connector-{name}", daemon=True)
               for name in names}
    for thread in threads.values():
        thread.start()
    with tapped:   # every thread has its tap before the clock can run out
        tapped.wait_for(lambda: len(taps) == len(names))
    results: dict[str, Result] = {}
    deadline = t0 + budget_s
    while len(results) < len(names):
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            break
        try:
            result = done.get(timeout=remaining)
        except queue.Empty:
            break
        results[result.connector] = result
        if report:
            report(result)
    while not done.empty():   # finished in the last instant: still in time
        result = done.get()
        results[result.connector] = result
        if report:
            report(result)
    background = []
    for name in names:
        if name in results:
            continue
        with lock:
            if name in claimed:   # finished between the loop and here: it is in the queue
                result = None
            else:
                claimed.add(name)
                ids = common.seal_tap(taps[name])
                result = Result(name, "partial", ids, partial_detail(budget_s, len(ids)),
                                round((time.perf_counter() - t0) * 1000, 1))
                background.append(threads[name])
        if result is None:
            result = done.get()
        results[result.connector] = result
        if report:
            report(result)
    return Fetch(results, background, round((time.perf_counter() - t0) * 1000, 1))
