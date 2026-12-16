"""A scripted desk for the controller tests (B5): fake connectors that write real ledger entries, and scripted model
replies that read evidence IDs out of the prompt they are given (IDs depend on which connector wrote first)."""
from __future__ import annotations

import json
import re
import threading
from typing import Any, Callable

from stockdesk import common
from stockdesk.engine import adapters, connectors, events
from stockdesk.engine import controller as ctl

Q = "2025-06-01/2025-08-31"
BAR = "2026-12-12"
NEWS_DAY = "2026-12-10"

LEDGER: dict[str, Any] = {
    "fund": [("Revenue, NKE quarterly", 12_400_000_000, "USD", Q, "T1"),
             ("Gross margin, NKE quarterly", 0.432, "ratio", Q, "T1"),
             ("Net income, NKE quarterly", 1_050_000_000, "USD", Q, "T1")],
    "tech": [("RSI(14) (NKE)", 61.4, "index", BAR, "T2"),
             ("SMA200 (NKE)", 74.25, "USD", BAR, "T2"),
             ("Volume vs 20-day average (NKE)", 1.83, "x", BAR, "T2")],
    "move": [("8-K 0000320187-26-000050 (NKE): items 2.02; label earnings (news)", "earnings", "label", NEWS_DAY, "T1"),
             ("Company-specific move vs SPY on 2026-12-10 (NKE)", 2.41, "sd", NEWS_DAY, "T2"),
             ("News state on 2026-12-10 (NKE)", "CONFIRMED", "state", NEWS_DAY, "T2")],
    "precedent": [(f"Events used, {w}-session window (NKE)", 40, "events", "2016-01-01/2026-12-12", "T2")
                  for w in (5, 30, 90, 250)],
    "news": [("News article: Nike names new CFO", "Nike names new CFO", "text", NEWS_DAY, "unrated")],
    "deals": ("no_data", "no_data: no 13D/13G or 8-K 1.01/2.01 in the last 365 days"),
    "filings": ("no_data", "no_data: no 10-K in the window"),
}
MOVE_DATA = {"sessions": [{"session": "2026-09-15"}], "as_of": BAR}


def write(run: str, name: str, rows: list[tuple]) -> list[str]:
    return [common.write_evidence(run, tool=f"{name}.py", fact=f, value=v, unit=u, period=p, source="fixture", url="",
                                  locator="loc", source_tier=t)["id"] for f, v, u, p, t in rows]


def fake_run_one(spec: dict[str, Any]) -> Callable[..., connectors.Result]:
    def run_one(run: str, ticker: str, name: str) -> connectors.Result:
        item = spec[name]
        if callable(item):
            return item(run, ticker, name)
        if isinstance(item, tuple):
            return connectors.Result(name, item[0], [], item[1], 1.0)
        return connectors.Result(name, "ok", write(run, name, item), None, 1.0, MOVE_DATA if name == "move" else {})
    return run_one


def idof(user: str, prefix: str) -> str:
    match = re.search(r"^(E\d+) \| " + re.escape(prefix), user, re.MULTILINE)
    assert match, f"{prefix!r} not in the prompt"
    return match.group(1)


def fact(text: str, value: str, unit: str, family: str, period: str, cite: str) -> dict[str, Any]:
    return {"type": "fact", "text": f"{text} {value} [{cite}]", "value": value, "unit": unit, "family": family,
            "period": period, "cite": cite}


def fundamental_r1(user: str) -> str:
    rev, gm = idof(user, "Revenue"), idof(user, "Gross margin")
    return json.dumps({"stance": {"short": "neutral", "medium": "bullish", "long": "bullish"}, "claims": [
        fact("Quarterly revenue was", "12.40B", "USD", "revenue", Q, rev),
        fact("Gross margin was", "43.2%", "ratio", "gross_margin", Q, gm),
        {"type": "analysis", "text": "Margins held up while revenue grew", "cite": [gm]}]})


def technical_r1(user: str) -> str:
    rsi, sma = idof(user, "RSI"), idof(user, "SMA200")
    return json.dumps({"stance": {"short": "bullish", "medium": "bullish", "long": "neutral"}, "claims": [
        fact("Momentum: RSI at", "61.4", "index", "rsi", BAR, rsi),
        fact("The long average sits at", "$74.25", "USD", "sma200", BAR, sma)]})


def news_r1(user: str) -> str:
    art = idof(user, "News article")
    return json.dumps({"stance": {"short": "positive", "medium": "neutral", "long": "neutral"}, "claims": [
        {"type": "event", "text": "Nike named a new chief financial officer", "cite": [art]}]})


def chief_questions(user: str) -> str:
    sma = idof(user, "SMA200")
    return json.dumps({"questions": [{"target": "technical", "cites": [sma],
                                      "question": "Does the long average support the medium view?"}]})


def technical_r2(user: str) -> str:
    sma = idof(user, "SMA200")
    return json.dumps({"claims": [fact("Price context: the long average is", "$74.25", "USD", "sma200", BAR, sma)]})


def chief_verdict(user: str) -> str:
    rev, gm, rsi = idof(user, "Revenue"), idof(user, "Gross margin"), idof(user, "RSI")
    return json.dumps({
        "horizons": {"short": {"direction": "bullish", "why": f"Momentum is firm [{rsi}]"},
                     "medium": {"direction": "bullish", "why": f"Revenue and margins held up [{rev}, {gm}]"},
                     "long": {"direction": "bullish", "why": f"Margins support the long view [{gm}]"}},
        "proofs": [rev, gm, rsi],
        "flips": [{"kind": "metric_threshold", "text": "Gross margin falls back below the year-ago level", "ref": gm}],
        "disagreement": "News is neutral beyond the short horizon."})


def chief_human(user: str) -> str:
    rev = idof(user, "Revenue")
    return json.dumps({"claims": [fact("The filed quarterly revenue is", "12.40B", "USD", "revenue", Q, rev)]})


def script(**over: Any) -> dict[str, list[Any]]:
    base = {"fundamental:round1": [fundamental_r1], "technical:round1": [technical_r1], "news:round1": [news_r1],
            "chief:round2": [chief_questions], "technical:round2": [technical_r2], "chief:verdict": [chief_verdict],
            "chief:human": [chief_human]}
    base.update({k.replace("__", ":"): v for k, v in over.items()})
    return base


EXPECTED_CARD = """DOJI · NKE · {run}
Medium term: bullish (high confidence)

Short  bullish  high                Momentum is firm [{rsi}]
Medium bullish  high                Revenue and margins held up [{rev}, {gm}]
Long   bullish  medium              Margins support the long view [{gm}]

Proofs: {rev}, {gm}, {rsi}
What would change it:
  - Gross margin falls back below the year-ago level [{gm}]
Disagreement: News is neutral beyond the short horizon.
Citations: 4 of 4 verified, 0 corrected

Research only, not financial advice."""


def ids_by_fact(run: str) -> dict[str, str]:
    out = {}
    for entry in common.list_evidence(run):
        for key, prefix in (("rev", "Revenue"), ("gm", "Gross margin"), ("rsi", "RSI"), ("sma", "SMA200"),
                            ("news", "News article")):
            if entry["fact"].startswith(prefix):
                out.setdefault(key, entry["id"])
    return out


def normalized(run: str, text: str) -> str:
    """Evidence IDs replaced by their facts (IDs differ between runs: connectors race for them)."""
    facts = {e["id"]: e["fact"] for e in common.list_evidence(run)}
    text = text.replace(run, "<run>")
    return re.sub(r"\bE\d+\b", lambda m: f"<{facts.get(m.group(0), m.group(0))}>", text)


def start(monkeypatch, spec: dict[str, Any] | None = None, sc: dict[str, list[Any]] | None = None,
          log: events.EventLog | None = None, adapter: Any = None, **kwargs: Any) -> ctl.Controller:
    monkeypatch.setattr(connectors, "run_one", fake_run_one(spec or LEDGER))
    adapter = adapter or adapters.ScriptedAdapter(script=sc or script())
    return ctl.Controller.start("NKE", "medium", "scripted", "scripted", log=log or events.EventLog(),
                                adapter=adapter, validate=lambda t: None, sleep=lambda s: None, **kwargs)


class Crash(BaseException):
    """A process dying: not an Exception, so nothing in the controller catches it."""


class CrashLog(events.EventLog):
    """An event log whose process dies after `after` more events: that append and every later one raise Crash."""

    def __init__(self, after: int):
        super().__init__()
        self.left = after
        self.dead = False
        self.guard = threading.Lock()

    def append_many(self, run_id, items):
        with self.guard:
            if self.dead or self.left < len(items):
                self.dead = True
                raise Crash()
            self.left -= len(items)
        return super().append_many(run_id, items)
