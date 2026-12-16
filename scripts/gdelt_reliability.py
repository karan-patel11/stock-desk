#!/usr/bin/env python3
"""gdelt_reliability.py: how often GDELT's article list works, measured over a day. A live check: opt-in, run by
hand, never by the desk or the tests (CLAUDE.md rule 9). It makes one GDELT request per trial and nothing else.

  python scripts/gdelt_reliability.py start [--ticker AAPL] [--trials 100] [--interval 900] [--out DIR]
      starts the trials as a detached background job (its own session, so closing the terminal or Claude does not
      stop it) and returns. DIR defaults to live/gdelt-<ticker>-<local date and time>/ (git-ignored). Start again
      with the same --out to resume a job that died (for example after a restart): logged trials are kept.
  python scripts/gdelt_reliability.py status DIR    trials done, the last outcome, whether the job is alive
  python scripts/gdelt_reliability.py report DIR    writes DIR/report.md from the trials logged so far
  python scripts/gdelt_reliability.py run --out DIR the trial loop itself, in the foreground (what start runs)

A trial is ONE artlist request: the first request a run's news connector makes (`news.py --ticker AAPL --days 90`,
arguments from engine/connectors.py), with the same URL and parameters, the generic User-Agent and the same 30 s
timeout. Left out on purpose, so every trial is a fresh request and trials stay independent:
- the response cache: nothing is read from it or written to it;
- retries: a run retries a network error or a 5xx twice; a trial records the first attempt only;
- the second request (timelinetone).
There is no refusal marker in the code (16 Dec 2026): a refused request fails that run at once and nothing
remembers it. Requests still wait for the desk's shared GDELT pacing (6 s apart across processes, the timestamp
file in cache/pace/), so a trial never lands within 6 s of a desk run's own GDELT request. That wait is logged and
is not part of the latency.

Each trial gets one class:
  ok_useful  HTTP 200 with JSON holding at least one headline that names the company (its configured news name,
             as a whole word, any case)
  ok_noise   HTTP 200 with JSON or an empty body, but no headline that names the company
  refused    HTTP 429 or 403, or a 200 whose body is GDELT's rate-limit message
  timeout    no answer within the timeout (connect or read)
  network    anything else: a DNS, connection, TLS or reset error, HTTP 5xx or another status, a body that is not
             the JSON GDELT promises
Latency is the request alone: from sending it to having the whole body, or the error.
The report also shows a strict useful rule beside the lenient one, if a "rule" line called strict is in the log
(Karan froze one on 16 Dec, after trial 1): it is applied to the logged headlines, with the terms as frozen there.
It splits network into HTTP 5xx and the rest. Timeout and network are first attempts only (a run retries twice).

While it runs, the job keeps the Mac from idle sleep (`caffeinate -i -w <its pid>`, which ends with the job; the
display may still sleep, and closing a laptop's lid still sleeps it). A trial that falls due while the Mac slept
runs on wake, after 30 s for the network to come back, and is marked after_sleep; the next trial is 15 minutes
after it, so consecutive trials are never closer than the interval.

Output, in DIR: trials.jsonl (a header line, then one line per trial, with the headlines so a class can be
checked), report.md, job.log (the job's own messages), job.pid while it runs. Nothing here is committed.
"""
from __future__ import annotations

import argparse
import inspect
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import urlencode, urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))  # a repo checkout without pip install
from stockdesk import common, news  # noqa: E402
from stockdesk.engine import connectors  # noqa: E402

CLASSES = ("ok_useful", "ok_noise", "refused", "timeout", "network")
FAILURES = frozenset({"refused", "timeout", "network"})
TICKER = "AAPL"
TRIALS = 100
INTERVAL_S = 900.0
TIMEOUT_S = float(inspect.signature(common.http_get).parameters["timeout"].default)  # news.py passes none
SLEEP_GAP_S = 60.0  # a wait that took this much longer by the wall clock than by uptime: the Mac slept
SETTLE_S = 30.0     # after a sleep, time for the network to come back before the trial
NAP_S = 30.0        # waits are cut into naps this long, so a wake is noticed within NAP_S
Z95 = 1.959963984540054
LOG_FILE, REPORT_FILE, PID_FILE, JOB_LOG = "trials.jsonl", "report.md", "job.pid", "job.log"
VERSION = 1
MATCH_KEYS = ("version", "ticker", "url", "trials", "interval_s", "timeout_s")  # a resumed log must agree on these


# --------------------------------------------------------------------------
# The request and one trial
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Request:
    ticker: str
    name: str
    days: int
    url: str


def run_request(ticker: str) -> Request:
    """The artlist request a run's news connector sends for `ticker` (its arguments come from engine/connectors.py;
    tests check the URL against the one news.main sends)."""
    ticker = common.normalize_ticker(ticker)
    args = connectors.CONNECTORS["news"].args(ticker)
    days = int(args[args.index("--days") + 1])
    name = news.company_name(ticker)
    params = {"query": news.QUERY_TEMPLATE.format(name=name), "format": "json", "timespan": f"{days}d",
              "mode": "artlist", "maxrecords": news.MAX_ARTICLES, "sort": "datedesc"}
    url = f"{news.GDELT_URL}?{urlencode(sorted((k, str(v)) for k, v in params.items()))}"
    return Request(ticker, name, days, url)


def names_company(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", re.IGNORECASE)


def classify(status: int | None, text: str, error: BaseException | None, name: str) -> dict[str, Any]:
    """One trial's class and what it rests on. The same answer always gets the same class."""
    if error is not None:
        kind = "timeout" if isinstance(error, requests.Timeout) else "network"
        return {"class": kind, "detail": type(error).__name__}
    if status in (429, 403):
        return {"class": "refused", "detail": f"HTTP {status}"}
    if status != 200:
        return {"class": "network", "detail": f"HTTP {status}"}
    try:
        news._validate_body(text)  # the connector's own rule: the rate-limit message, or a body that is not JSON
    except common.ToolError as exc:
        if exc.code == "rate_limited":
            return {"class": "refused", "detail": "HTTP 200 with the rate-limit message"}
        return {"class": "network", "detail": "HTTP 200 with a body that is not JSON"}
    try:
        articles = news.parse_articles(text)
    except (AttributeError, TypeError, ValueError):
        return {"class": "network", "detail": "HTTP 200 with JSON of an unexpected shape"}
    pattern = names_company(name)
    useful = [a for a in articles if pattern.search(a["title"])]
    seen = sorted(a["seendate"] for a in articles if a.get("seendate"))
    detail = f"{len(useful)} of {len(articles)} headlines name {name}" if articles else "no articles"
    return {"class": "ok_useful" if useful else "ok_noise", "detail": detail, "articles": len(articles),
            "useful": len(useful), "newest_seen": seen[-1] if seen else None,
            "titles": [a["title"] for a in articles]}


def send(req: Request, *, timeout: float, get: Callable[..., Any] | None = None,
         perf: Callable[[], float] = time.perf_counter) -> dict[str, Any]:
    """One request, no cache, no retry. Any exception is a failed trial, never a crashed job."""
    headers = {"User-Agent": common.user_agent(required=False), "Accept-Encoding": "gzip, deflate"}
    get = get or common._requests_get
    status, text, error, head = None, "", None, {}
    start = perf()
    try:
        response = get(req.url, headers=headers, timeout=timeout)
        status, text = response.status_code, response.text or ""
        head = response.headers or {}
    except Exception as exc:  # requests' own errors, and anything unexpected
        error = exc
    latency = perf() - start
    result = classify(status, text, error, req.name)
    result.update({"status": status, "latency_s": round(latency, 3), "bytes": len(text.encode("utf-8")),
                   "retry_after": head.get("Retry-After"), "content_type": head.get("Content-Type")})
    if result["class"] not in ("ok_useful", "ok_noise") and text:
        result["body_head"] = " ".join(text.split())[:160]
    if error is not None and str(error):
        result["error"] = " ".join(str(error).split())[:200]
    return result


# --------------------------------------------------------------------------
# The trial loop
# --------------------------------------------------------------------------

def uptime() -> float:
    """Seconds that stop while the Mac sleeps (CLOCK_UPTIME_RAW), so wall time minus this shows a sleep."""
    if hasattr(time, "CLOCK_UPTIME_RAW"):
        return time.clock_gettime(time.CLOCK_UPTIME_RAW)
    return time.monotonic()  # Linux: stops during suspend too


@dataclass
class Clock:
    wall: Callable[[], float] = time.time
    uptime: Callable[[], float] = uptime
    perf: Callable[[], float] = time.perf_counter
    sleep: Callable[[float], None] = time.sleep


def iso(epoch: float, ms: bool = False) -> str:
    moment = datetime.fromtimestamp(epoch, timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + (f".{moment.microsecond // 1000:03d}" if ms else "") + "Z"


def epoch_of(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def read_log(path: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not path.is_file():
        return None, []
    header, trials = None, []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue  # a line cut short when the job was killed mid-write
        if record.get("kind") == "header" and header is None:
            header = record
        elif record.get("kind") == "trial":
            trials.append(record)
    return header, trials


def append(path: Path, record: dict[str, Any]) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def header_for(req: Request, trials: int, interval: float, timeout: float) -> dict[str, Any]:
    return {"kind": "header", "version": VERSION, "ticker": req.ticker, "company_name": req.name, "days": req.days,
            "url": req.url, "trials": trials, "interval_s": interval, "timeout_s": timeout,
            "user_agent": common.user_agent(required=False), "retries": 0, "cache": "off",
            "refusal_marker": "none in the code", "pacing_s": news.GDELT_INTERVAL}


def run_trials(out: Path, req: Request, *, trials: int = TRIALS, interval: float = INTERVAL_S,
               timeout: float = TIMEOUT_S, clock: Clock | None = None, get: Callable[..., Any] | None = None,
               pace: bool = True, settle: float = SETTLE_S, header_extra: dict[str, Any] | None = None,
               say: Callable[[str], None] = print) -> list[dict[str, Any]]:
    """Run (or resume) the trials, one log line each. Trial k+1 starts `interval` after trial k started."""
    clock = clock or Clock()
    out.mkdir(parents=True, exist_ok=True)
    path = out / LOG_FILE
    header, done = read_log(path)
    want = header_for(req, trials, interval, timeout)
    if header is None:
        append(path, {**want, "started_at": iso(clock.wall()), **(header_extra or {})})
    elif any(header.get(key) != want[key] for key in MATCH_KEYS):
        diff = ", ".join(f"{k} {header.get(k)!r} -> {want[k]!r}" for k in MATCH_KEYS if header.get(k) != want[k])
        raise SystemExit(f"{path} was started with other settings ({diff}); use a new --out")
    elif done:
        say(f"resuming after trial {done[-1]['n']} of {trials}")
    n = len(done)
    previous = epoch_of(done[-1]["started_at"]) if done else None
    next_at = previous + interval if previous is not None else clock.wall()
    host = urlparse(req.url).netloc
    while n < trials:
        wall0, up0 = clock.wall(), clock.uptime()
        while (left := next_at - clock.wall()) > 0:
            clock.sleep(min(left, NAP_S))
        slept = (clock.wall() - wall0) - (clock.uptime() - up0)
        after_sleep = slept > SLEEP_GAP_S
        if after_sleep:
            clock.sleep(settle)
        waited = 0.0
        if pace:
            before = clock.perf()
            common._pace(host, news.GDELT_INTERVAL)
            waited = clock.perf() - before
        started = clock.wall()
        result = send(req, timeout=timeout, get=get, perf=clock.perf)
        n += 1
        record = {"kind": "trial", "n": n, "scheduled_at": iso(next_at), "started_at": iso(started, ms=True),
                  "late_s": round(max(0.0, started - next_at), 1),
                  "gap_s": None if previous is None else round(started - previous, 1),
                  "after_sleep": after_sleep, "slept_s": round(slept, 1) if after_sleep else 0.0,
                  "pace_wait_s": round(waited, 3), **result}
        append(path, record)
        done.append(record)
        say(f"trial {n}/{trials} {record['started_at']} {result['class']} "
            f"{result['latency_s']:.2f} s ({result['detail']})")
        previous, next_at = started, started + interval
    return done


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------

def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """The Wilson score interval for k of n; None when n is 0."""
    if n <= 0:
        return None
    p, z2 = k / n, z * z
    denom = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest rank: the smallest value with at least q% of the values at or below it. Always an observed value."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(q / 100 * len(ordered))) - 1]


def read_rule(path: Path, name: str = "strict") -> dict[str, Any] | None:
    """The last rule line called `name` in a trials log (a rule frozen while the job ran), or None."""
    rule = None
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("kind") == "rule" and record.get("name") == name:
                rule = record
    return rule


def _phrase(term: str) -> re.Pattern[str]:
    body = r"\s+".join(re.escape(word) for word in term.split())
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.IGNORECASE)


def strict_test(rule: dict[str, Any]) -> Callable[[str], bool]:
    """A headline test built from the rule as frozen in the log (its terms, not a copy kept in this file)."""
    company = [_phrase(t) for t in rule["headline_must_name"]]
    terms = [_phrase(t) for t in rule["and_one_of"]]
    never = [_phrase(t) for t in rule["never_counts_if_names"]]

    def passes(title: str) -> bool:
        return (any(p.search(title) for p in company) and any(p.search(title) for p in terms)
                and not any(p.search(title) for p in never))

    return passes


def strict_class(t: dict[str, Any], passes: Callable[[str], bool]) -> str:
    """The trial's class under the strict rule: only ok trials can move, from their logged headlines."""
    if t.get("class") not in ("ok_useful", "ok_noise"):
        return str(t.get("class"))
    return "ok_useful" if any(passes(title) for title in t.get("titles") or []) else "ok_noise"


def is_5xx(t: dict[str, Any]) -> bool:
    return t.get("class") == "network" and isinstance(t.get("status"), int) and t["status"] >= 500


def summarize(trials: list[dict[str, Any]], tz: tzinfo, interval: float = INTERVAL_S,
              rule: dict[str, Any] | None = None) -> dict[str, Any]:
    n = len(trials)
    by_class = {c: [t for t in trials if t.get("class") == c] for c in CLASSES}
    passes = strict_test(rule) if rule else None

    def fails(group: list[dict[str, Any]]) -> int:
        return sum(t.get("class") in FAILURES for t in group)

    def useless(group: list[dict[str, Any]]) -> int:
        return sum(t.get("class") != "ok_useful" for t in group)

    def useless_strict(group: list[dict[str, Any]]) -> int | None:
        return None if passes is None else sum(strict_class(t, passes) != "ok_useful" for t in group)

    def latency(group: list[dict[str, Any]]) -> tuple[float | None, float | None]:
        values = [float(t["latency_s"]) for t in group]
        return percentile(values, 50), percentile(values, 95)

    pairs = list(zip(trials, trials[1:]))
    after_refusal = [b for a, b in pairs if a.get("class") == "refused"]
    after_other = [b for a, b in pairs if a.get("class") != "refused"]
    hours: dict[int, list[dict[str, Any]]] = {}
    for t in trials:
        hours.setdefault(datetime.fromtimestamp(epoch_of(t["started_at"]), tz).hour, []).append(t)
    answered = by_class["ok_useful"] + by_class["ok_noise"]
    server = [t for t in by_class["network"] if is_5xx(t)]
    other_network = [t for t in by_class["network"] if not is_5xx(t)]
    strict = None
    if passes is not None:
        strict_useful = sum(strict_class(t, passes) == "ok_useful" for t in answered)
        strict = {"ok_useful": strict_useful, "ok_noise": len(answered) - strict_useful,
                  "useless": (n - strict_useful, n), "noise_when_answered": (len(answered) - strict_useful,
                                                                              len(answered))}
    return {
        "n": n,
        "counts": {c: len(group) for c, group in by_class.items()},
        "latency": {**{c: latency(group) for c, group in by_class.items()}, "all": latency(trials),
                    "network_5xx": latency(server), "network_other": latency(other_network)},
        "network_5xx": (len(server), n),
        "network_other": (len(other_network), n),
        "failure": (fails(trials), n),
        "useless": (useless(trials), n),
        "noise_when_answered": (len(by_class["ok_noise"]), len(answered)),
        "strict": strict,
        "after_refusal": (fails(after_refusal), len(after_refusal)),
        "after_other": (fails(after_other), len(after_other)),
        "over_budget": (sum(float(t["latency_s"]) > connectors.FETCH_BUDGET_S for t in trials), n),
        "by_hour": {h: (len(group), fails(group), useless(group)) for h, group in sorted(hours.items())},
        "by_hour_strict": {h: useless_strict(group) for h, group in sorted(hours.items())},
        "late": sum(float(t.get("late_s") or 0) > SLEEP_GAP_S for t in trials),
        "after_sleep": sum(bool(t.get("after_sleep")) for t in trials),
        "long_gaps": sum(float(t.get("gap_s") or 0) > 1.5 * interval for t in trials),
    }


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def _rate(k: int, n: int) -> str:
    interval = wilson(k, n)
    if interval is None:
        return "0 / 0 | – | –"
    return f"{k} / {n} | {_pct(k / n)} | {_pct(interval[0])} – {_pct(interval[1])}"


def _rate_cell(k: int, n: int) -> str:
    interval = wilson(k, n)
    if interval is None:
        return "0 / 0"
    return f"{k} / {n}, {_pct(k / n)} ({_pct(interval[0])} – {_pct(interval[1])})"


def _secs(x: float | None) -> str:
    return "–" if x is None else f"{x:.2f} s"


def _offset(tz: tzinfo) -> str:
    raw = datetime.now(tz).strftime("%z") or "+0000"
    return f"UTC{raw[0]}{raw[1:3]}:{raw[3:5]}"


def render(header: dict[str, Any], trials: list[dict[str, Any]], tz: tzinfo, now: datetime | None = None,
           rule: dict[str, Any] | None = None) -> str:
    interval = float(header.get("interval_s", INTERVAL_S))
    s = summarize(trials, tz, interval, rule)
    offset = _offset(tz)
    local = lambda stamp: datetime.fromtimestamp(epoch_of(stamp), tz).strftime("%Y-%m-%d %H:%M")  # noqa: E731
    now = now or datetime.now(tz)
    name = header.get("company_name", "?")
    lines = [
        f"# GDELT reliability: {header.get('ticker')} article list, {s['n']} trials",
        "",
        f"Measured by `scripts/gdelt_reliability.py`, a live check outside any run. "
        f"Report written {now.astimezone(tz):%Y-%m-%d %H:%M} ({offset}).",
        "",
        "## What was measured",
        "",
        f"- One artlist request per trial: the first request a run's news connector sends. Query "
        f"`{news.QUERY_TEMPLATE.format(name=name)}`, last {header.get('days')} days, {news.MAX_ARTICLES} records, "
        f"newest first; generic User-Agent; {header.get('timeout_s', TIMEOUT_S):g} s timeout.",
        "- Left out: the response cache, retries, and the second request (timelinetone). There is no refusal "
        "marker in the code.",
        "- **Timeout and network results are first attempts only.** A real run retries a network error or a 5xx "
        "twice (a refusal never), so a run fails less often than these rows, and takes longer when it retries.",
    ]
    if trials:
        lines.append(f"- {s['n']} of {header.get('trials')} trials, one every {interval / 60:g} min, from "
                     f"{local(trials[0]['started_at'])} to {local(trials[-1]['started_at'])} ({offset}). "
                     f"Code: git {header.get('git', 'unknown')}. Pacing: {header.get('pacing', 'unknown')}.")
        lines.append(f"- Schedule: {s['late']} trials started more than {SLEEP_GAP_S:g} s late, {s['after_sleep']} "
                     f"right after the Mac slept, and {s['long_gaps']} came more than {1.5 * interval / 60:g} min "
                     f"after the trial before.")
    else:
        lines.append(f"- No trials logged yet (of {header.get('trials')}).")
    lines += ["", "## Outcomes (lenient useful rule)", "", "| Class | Trials | Share | Latency p50 | Latency p95 |",
              "|---|---:|---:|---:|---:|"]
    rows = [(c, s["counts"][c], s["latency"][c]) for c in ("ok_useful", "ok_noise", "refused", "timeout")]
    rows += [("network: HTTP 5xx", s["network_5xx"][0], s["latency"]["network_5xx"]),
             ("network: other (connection, DNS, TLS, other status, bad body)", s["network_other"][0],
              s["latency"]["network_other"])]
    for label, count, (p50, p95) in rows:
        share = _pct(count / s["n"]) if s["n"] else "–"
        lines.append(f"| {label} | {count} | {share} | {_secs(p50)} | {_secs(p95)} |")
    p50, p95 = s["latency"]["all"]
    lines.append(f"| all | {s['n']} | {'100.0%' if s['n'] else '–'} | {_secs(p50)} | {_secs(p95)} |")
    strict = s["strict"]
    lines += ["", "## Useful: lenient and strict rules, side by side", ""]
    if strict is None:
        lines.append("No strict rule is frozen in this log.")
    else:
        lines += ["| | Lenient | Strict |", "|---|---|---|",
                  f"| ok_useful trials | {s['counts']['ok_useful']} | {strict['ok_useful']} |",
                  f"| ok_noise trials | {s['counts']['ok_noise']} | {strict['ok_noise']} |",
                  f"| Useless: anything but ok_useful, of all trials (95% Wilson) | {_rate_cell(*s['useless'])} | "
                  f"{_rate_cell(*strict['useless'])} |",
                  f"| Noise when GDELT answered: ok_noise, of ok trials (95% Wilson) | "
                  f"{_rate_cell(*s['noise_when_answered'])} | {_rate_cell(*strict['noise_when_answered'])} |",
                  "",
                  f"- Lenient: a headline names the company (\"{name}\", whole word, any case). This is the class "
                  "the job wrote at each trial.",
                  f"- Strict (frozen in the log at {rule.get('frozen_at')}, after {rule.get('trials_logged_before')} "
                  f"trial(s), by {rule.get('requested_by')}): a headline names one of "
                  f"{', '.join(rule['headline_must_name'])} and one of {', '.join(rule['and_one_of'])}; "
                  f"a headline naming {' or '.join(rule['never_counts_if_names'])} never counts. "
                  f"{rule.get('matching', '')[:1].upper()}{rule.get('matching', '')[1:]}. Applied to the logged headlines."]
    lines += ["", "## Rates, with 95% Wilson intervals", "", "| Rate | Trials | Rate | 95% interval |",
              "|---|---:|---:|---|",
              f"| Failure: refused, timeout or network, of all trials | {_rate(*s['failure'])} |",
              f"| Server error (HTTP 5xx), of all trials | {_rate(*s['network_5xx'])} |",
              f"| Network error other than 5xx, of all trials | {_rate(*s['network_other'])} |",
              f"| Failure on the trial after a refusal | {_rate(*s['after_refusal'])} |",
              f"| Failure on the trial after any other outcome | {_rate(*s['after_other'])} |",
              f"| Slower than the {connectors.FETCH_BUDGET_S:g} s fetch budget, of all trials | "
              f"{_rate(*s['over_budget'])} |"]
    lines += ["", f"## By hour of day ({offset})", "",
              "| Hour | Trials | Failures | Failure rate | Useless, lenient | Useless, strict |",
              "|---|---:|---:|---:|---:|---:|"]
    for hour, (count, failed, wasted) in s["by_hour"].items():
        strict_wasted = s["by_hour_strict"][hour]
        strict_cell = "–" if strict_wasted is None else _pct(strict_wasted / count)
        lines.append(f"| {hour:02d} | {count} | {failed} | {_pct(failed / count)} | {_pct(wasted / count)} | "
                     f"{strict_cell} |")
    lines += ["", "## How to read it", "",
              "- Latency is one request, from sending it to having the whole body or the error; the 6 s pacing "
              "wait is not in it. Percentiles are nearest rank, so with few trials in a class p95 is about its "
              "largest value.",
              "- Neither useful rule can tell the company from a namesake for certain; every headline is in "
              "trials.jsonl.",
              "- \"After a refusal\" pairs each refused trial with the next trial, one interval later.",
              f"- About {max(1, round(3600 / interval))} trials fall in each hour of the day, so hourly rates are rough."]
    if trials:
        first = datetime.fromtimestamp(epoch_of(trials[0]["started_at"]), tz)
        lines.append(f"- Trials start about {first.minute % 15:02d}:{first.second:02d} past a quarter hour, and "
                     "GDELT refreshes every 15 minutes, so that phase was not varied.")
    return "\n".join(lines) + "\n"


def write_report(out: Path, tz: tzinfo | None = None) -> Path:
    header, trials = read_log(out / LOG_FILE)
    if header is None:
        raise SystemExit(f"no trials log in {out}")
    tz = tz or datetime.now().astimezone().tzinfo
    path = out / REPORT_FILE
    common.write_atomic(path, render(header, trials, tz, rule=read_rule(out / LOG_FILE)))
    return path


# --------------------------------------------------------------------------
# The detached job
# --------------------------------------------------------------------------

def git_rev() -> str:
    try:
        rev = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(ROOT), "diff", "--quiet", "HEAD", "--", "src", "scripts"],
                               capture_output=True, timeout=10).returncode != 0
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return (rev or "unknown") + (" with uncommitted changes" if dirty else "")


def pacing_kind(host: str) -> str:
    try:
        folder = common.cache_root() / "pace"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / re.sub(r"[^A-Za-z0-9.\-]", "_", host), "a+", encoding="utf-8"):
            pass
    except (OSError, common.ToolError):
        return "this process only (the shared pace file is not writable)"
    return "shared with desk runs (6 s apart)"


def keep_awake() -> subprocess.Popen[bytes] | None:
    exe = shutil.which("caffeinate")
    if not exe:
        return None
    return subprocess.Popen([exe, "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def job_pid(out: Path) -> int | None:
    """The pid of the job writing to `out`, if it is alive."""
    try:
        pid = int((out / PID_FILE).read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return None
    command = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
    return pid if "gdelt_reliability" in command else None


def _stop(signum: int, _frame: Any) -> None:
    raise SystemExit(128 + signum)


def run_job(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    req = run_request(args.ticker)
    (out / PID_FILE).write_text(f"{os.getpid()}\n", encoding="utf-8")
    awake = keep_awake()
    signal.signal(signal.SIGTERM, _stop)
    extra = {"git": git_rev(), "keep_awake": "caffeinate -i" if awake else "off",
             "pacing": pacing_kind(urlparse(req.url).netloc), "python": sys.version.split()[0]}
    try:
        run_trials(out, req, trials=args.trials, interval=args.interval, header_extra=extra,
                   say=lambda line: print(line, flush=True))
    finally:
        print(f"report: {write_report(out)}", flush=True)
        if awake is not None:
            awake.terminate()
        (out / PID_FILE).unlink(missing_ok=True)
    return 0


def start_job(args: argparse.Namespace) -> int:
    req = run_request(args.ticker)  # a ticker with no news name fails here, before anything starts
    out = Path(args.out).resolve() if args.out else \
        ROOT / "live" / f"gdelt-{req.ticker.lower()}-{datetime.now():%Y%m%d-%H%M}"
    if job_pid(out):
        print(f"a job is already writing to {out} (pid {job_pid(out)})")
        return 1
    out.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-u", str(Path(__file__).resolve()), "run", "--out", str(out),
               "--ticker", req.ticker, "--trials", str(args.trials), "--interval", f"{args.interval:g}"]
    with open(out / JOB_LOG, "ab") as log:
        proc = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
    time.sleep(2)
    if proc.poll() is not None:
        print(f"the job stopped at once (exit {proc.returncode}); see {out / JOB_LOG}")
        return 1
    hours = (args.trials - 1) * args.interval / 3600
    print(f"started pid {proc.pid}: {args.trials} trials, one every {args.interval / 60:g} min, "
          f"about {hours:.2f} h from the first to the last")
    print(f"output: {out}")
    return 0


def show_status(out: Path) -> int:
    header, trials = read_log(out / LOG_FILE)
    if header is None:
        print(f"no trials log in {out}")
        return 1
    pid = job_pid(out)
    print(f"{len(trials)} of {header['trials']} trials; job {'running, pid ' + str(pid) if pid else 'not running'}")
    if trials:
        last = trials[-1]
        when = datetime.fromtimestamp(epoch_of(last["started_at"])).astimezone()
        print(f"last: trial {last['n']} at {when:%Y-%m-%d %H:%M}: {last['class']} in {last['latency_s']:.2f} s "
              f"({last['detail']})")
        if pid and len(trials) < header["trials"]:
            due = datetime.fromtimestamp(epoch_of(last["started_at"]) + header["interval_s"]).astimezone()
            print(f"next: about {due:%Y-%m-%d %H:%M}")
    counts = Counter(t["class"] for t in trials)
    print("so far: " + ", ".join(f"{c} {counts.get(c, 0)}" for c in CLASSES))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gdelt_reliability.py",
                                     description="GDELT artlist reliability over a day (a live check, opt-in).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "run"):
        p = sub.add_parser(name)
        p.add_argument("--ticker", default=TICKER)
        p.add_argument("--trials", type=int, default=TRIALS)
        p.add_argument("--interval", type=float, default=INTERVAL_S, help="seconds between trials (60 or more)")
        p.add_argument("--out", required=(name == "run"), default=None)
    for name in ("status", "report"):
        sub.add_parser(name).add_argument("out")
    args = parser.parse_args(argv)
    if args.command in ("start", "run"):
        if not 1 <= args.trials <= 1000:
            parser.error("--trials must be 1-1000")
        if not 60 <= args.interval <= 86400:
            parser.error("--interval must be 60-86400 seconds (keep the load on GDELT light)")
    try:
        if args.command == "start":
            return start_job(args)
        if args.command == "run":
            return run_job(args)
        if args.command == "status":
            return show_status(Path(args.out))
        print(write_report(Path(args.out)))
        return 0
    except common.ToolError as exc:
        print(f"{exc.code}: {exc.detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
