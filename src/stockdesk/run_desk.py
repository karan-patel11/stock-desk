"""doji run: one research run through the controller (BUILD_PLAN B5).

  doji run TICKER [--goal short|medium|long|all] --adapter ID --model NAME [--fetch-budget S] [--wait-cache S]
  doji run --resume RUN [--adapter ID]          continue an open run from its log
  doji run --replay RUN                         rebuild a closed run offline from its recorded replies

Progress goes to stderr, one line per event; the verdict card goes to stdout. Ctrl-C leaves the run open: continue
it with --resume. After the card, connectors still filling the cache (partial fetches) get --wait-cache seconds
(default 60) to finish; nothing they find changes the run.

Exit 0 when the run finished with a verdict, 1 when it failed or the input was bad, 130 when interrupted.
"""
from __future__ import annotations

import argparse
import sys
import threading
from typing import Any, Sequence

from . import common
from .common import ToolError
from .engine import connectors, events
from .engine import controller as ctl


def describe(e: dict[str, Any]) -> str | None:
    """One progress line per event (no evidence values: the card and the evidence table carry those)."""
    p, t, who = e["payload"], e["type"], e["actor"]
    name = {"chief": "Yoko", "fundamental": "Theo", "technical": "Iris", "news": "Remy"}.get(who, who)
    if t == "run_started":
        return f"run {e['run_id']}: {p['ticker']}, goal {p['goal']}"
    if t == "fetch_done":
        extra = f" ({p['detail'][:120]})" if p.get("detail") and p["status"] != "ok" else ""
        return f"fetch {p['connector']}: {p['status']}, {len(p['entries'])} entries{extra}"
    if t == "model_call":
        return f"{name}: {p['purpose']} done in {p['ms'] / 1000:.1f} s" if "ms" in p else None
    if t == "verification":
        fails = sum(1 for r in p["results"] if r["status"] == "FAIL")
        return f"Jev: {p['role']} round {p['round']}: {len(p['results']) - fails} PASS, {fails} FAIL"
    if t == "question":
        return f"Yoko asks {p['target']}: {p['question'][:120]}"
    if t in ("paused", "resumed"):
        return f"{t} ({p['reason']}{', retry in ' + str(p['retry_after_s']) + ' s' if p.get('retry_after_s') else ''})"
    if t == "cap_hit":
        return f"cap reached: {p['cap']} ({p['value']})"
    if t == "run_failed":
        return f"run failed: {p['error']}: {p.get('detail', '')}"
    if t == "run_finished":
        return f"run finished: {p['calls']} model calls, {p.get('ms_total', 0) / 1000:.1f} s"
    return None


def _follow(log: events.EventLog, run: str, stop: threading.Event) -> None:
    for event in log.follow(run, idle_timeout=1.0, stop=stop):
        if event is not None:
            line = describe(event)
            if line:
                print(line, file=sys.stderr, flush=True)


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="doji run", description="One research run. Research only, not financial "
                                                                  "advice.")
    parser.add_argument("ticker", nargs="?")
    parser.add_argument("--goal", default="medium", choices=events.GOALS)
    parser.add_argument("--adapter")
    parser.add_argument("--model")
    parser.add_argument("--fetch-budget", type=float, default=connectors.FETCH_BUDGET_S,
                        help=f"seconds for the fetch phase (default {connectors.FETCH_BUDGET_S:g})")
    parser.add_argument("--wait-cache", type=float, default=60.0,
                        help="seconds to let partial connectors finish filling the cache after the card")
    parser.add_argument("--resume", metavar="RUN")
    parser.add_argument("--replay", metavar="RUN")
    try:
        args = parser.parse_args(list(argv))
    except SystemExit as exc:
        return int(exc.code or 0)
    log = events.EventLog()
    try:
        if args.replay:
            controller = ctl.Controller.replay(args.replay, log=log)
        elif args.resume:
            from .engine import adapters
            adapter = adapters.get(args.adapter) if args.adapter else None
            controller = ctl.Controller.resume(args.resume, log=log, adapter=adapter, budget_s=args.fetch_budget)
        else:
            if not args.ticker or not args.adapter or not args.model:
                raise ToolError("bad_input", "give TICKER, --adapter and --model (or --resume RUN / --replay RUN)")
            controller = ctl.Controller.start(args.ticker, args.goal, args.adapter, args.model, log=log,
                                              budget_s=args.fetch_budget)
    except (ToolError, Exception) as exc:   # AdapterError (unknown adapter) included
        detail = getattr(exc, "detail", str(exc))
        print(f"doji run: {getattr(exc, 'code', 'bad_input')}: {detail}", file=sys.stderr)
        return 1
    stop = threading.Event()
    follower = threading.Thread(target=_follow, args=(log, controller.run, stop), daemon=True)
    follower.start()
    try:
        result = controller.run_all()
    except KeyboardInterrupt:
        stop.set()
        print(f"\ninterrupted: run {controller.run} is still open; continue it with: doji run --resume "
              f"{controller.run}", file=sys.stderr)
        return 130
    follower.join(5)
    stop.set()
    if result.get("status") == "finished":
        print(ctl.render_card(controller.run, controller.ticker, result["verdict"]))
        if args.replay:
            same = ctl.canonical_stream(log.events(args.replay)) == ctl.canonical_stream(log.events(controller.run))
            print(f"replay {controller.run} of {args.replay}: {'byte-identical' if same else 'DIFFERENT'}",
                  file=sys.stderr)
        rc = 0
    else:
        print(f"no verdict: {result.get('error', result.get('status'))}: {result.get('detail', '')}", file=sys.stderr)
        print(f"evidence table: doji evidence-table --run {controller.run}", file=sys.stderr)
        rc = 1
    if controller.background:
        names = ", ".join(t.name.removeprefix("connector-") for t in controller.background)
        print(f"still filling the cache: {names} (up to {args.wait_cache:g} s; Ctrl-C to skip)", file=sys.stderr)
        try:
            left = controller.wait_background(args.wait_cache)
        except KeyboardInterrupt:
            left = ["skipped"]
        if left:
            print(f"left unfinished: {', '.join(left)}", file=sys.stderr)
    common.set_current_run(controller.run)
    return rc
