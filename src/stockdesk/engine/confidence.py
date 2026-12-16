"""Confidence v2 (CONTEXT section 7; ASSUMED from the 27 Nov design). Plain code: the same inputs always give the
same label, and nothing a model writes can change it.

Rules stated in CONTEXT section 7:
  - primaries by horizon: technical for short; fundamental and technical for medium; fundamental for long.
    News is never a primary: it can only lower confidence, on every horizon.
  - a primary with no data: CAP (at most medium). News with thin coverage: KEEP (no change).
  - every primary with no data: "not enough evidence" (no label, no direction shown).
  - the chief's direction differs from the code consensus of the primaries: low.
  - agreement counts only across independent evidence types, never twice (D4): news agreeing never raises, and
    precedents never raise (D3: fewer than 30 cases are shown as cases).
  - uncorrected citation failures lower confidence. Labels are low, medium or high; never percentages.

Where section 7 is silent, v1 (stockdesk/confidence.py) is kept, marked ASSUMED in DECISIONS.md (A13):
  - start at medium; each penalty lowers one level: an uncorrected citation failure; news opposing the
    direction; precedent not run, or fewer than 3 events in the horizon's window(s).
  - high only with no penalties, every checked citation passing, every primary with data and agreeing.
  - long is at most medium.
  - news with no data (a failed call) is treated like thin coverage: KEEP.
  - a non-primary analyst's stance has no effect on that horizon.
  - citations on user_supplied, excluded and unrated entries are left out (A16): they never move confidence.
  - a primary split (two primaries with data disagree) has no consensus, so any chief direction is "differs": low.
"""
from __future__ import annotations

from typing import Any

from .. import common
from .. import confidence as v1
from . import trust

LEVELS = ("low", "medium", "high")
HORIZONS = ("short", "medium", "long")
PRIMARY = {"short": ("technical",), "medium": ("fundamental", "technical"), "long": ("fundamental",)}
CEILING = {"short": 2, "medium": 2, "long": 1}
MISSING_PRIMARY_CAP = 1
MIN_PRECEDENT_EVENTS = v1.MIN_EVENTS
PRECEDENT_WINDOWS = v1.PRECEDENT_WINDOWS
ANALYST_STANCES = ("bullish", "bearish", "neutral", "no_data")
NEWS_STANCES = ("positive", "negative", "neutral", "insufficient_coverage", "no_data")
DIRECTIONS = ("bullish", "bearish", "neutral")
_OPPOSES = {"bullish": "negative", "bearish": "positive"}


def citations_for_confidence(run: str) -> dict[str, Any]:
    """common.citation_summary over entries that can back a fact (DECISIONS A16): user_supplied, excluded and
    unrated entries neither raise nor lower confidence."""
    latest = {i: r for i, r in common.latest_verifications(run).items() if i != common.ADVICE_ID}
    counted = []
    for eid, record in sorted(latest.items(), key=lambda kv: int(kv[0][1:])):
        entry = common.read_evidence(run, eid) or {}
        if trust.fact_support(entry) or record["result"] == "WITHDRAWN":
            continue
        counted.append((eid, record["result"]))
    uncorrected = [eid for eid, result in counted if result == "FAIL"]
    return {"checked": len(counted), "uncorrected": uncorrected,
            "all_pass": bool(counted) and not uncorrected}


def score(horizon: str, direction: str, stances: dict[str, str], precedent: dict[int, int] | None,
          citations: dict[str, Any]) -> dict[str, Any]:
    """One horizon. stances: {fundamental, technical, news} (round-1 stances when a shift was unsupported).
    precedent: events used per window (precedent.py), or None when it did not run.
    citations: {checked, uncorrected[], all_pass} (citations_for_confidence)."""
    if horizon not in HORIZONS:
        raise ValueError(f"unknown horizon {horizon!r}")
    if direction not in DIRECTIONS:
        raise ValueError(f"direction must be one of {DIRECTIONS}")
    for role in ("fundamental", "technical"):
        if stances.get(role) not in ANALYST_STANCES:
            raise ValueError(f"{role} stance must be one of {ANALYST_STANCES}")
    if stances.get("news") not in NEWS_STANCES:
        raise ValueError(f"news stance must be one of {NEWS_STANCES}")

    primaries = PRIMARY[horizon]
    with_data = [r for r in primaries if stances[r] != "no_data"]
    missing = [r for r in primaries if stances[r] == "no_data"]
    trace: list[str] = [f"primaries for {horizon}: {', '.join(primaries)}"]
    if not with_data:
        return {"horizon": horizon, "confidence": None, "not_enough_evidence": True, "consensus": None,
                "reasons": ["not enough evidence: every primary has no data"], "trace": trace}
    seen = {stances[r] for r in with_data}
    consensus = seen.pop() if len(seen) == 1 else None
    trace.append(f"consensus: {consensus or 'none (primaries split)'}")

    reasons: list[str] = []
    if citations["uncorrected"]:
        reasons.append("uncorrected citation failure: " + ", ".join(citations["uncorrected"]))
    if _OPPOSES.get(direction) == stances["news"]:
        reasons.append("news disagrees")
    if precedent is None:
        reasons.append("no precedent check")
    else:
        n = min(precedent.get(window, 0) for window in PRECEDENT_WINDOWS[horizon])
        if n < MIN_PRECEDENT_EVENTS:
            reasons.append(f"only {n} precedent events")
    notes: list[str] = []
    if stances["news"] in ("insufficient_coverage", "no_data"):
        notes.append(f"news: {stances['news'].replace('_', ' ')} (kept, no change)")

    value = 1 - len(reasons)
    if not reasons and citations["all_pass"] and not missing and consensus == direction:
        value = 2
        trace.append("high: no penalties, every checked citation passes, primaries agree with the direction")
    if missing and value > MISSING_PRIMARY_CAP:
        notes.append("capped at medium: no data from " + ", ".join(missing))
    if missing:
        value = min(value, MISSING_PRIMARY_CAP)
    if value > CEILING[horizon]:
        notes.append(v1.LONG_CAP_REASON)
    value = min(value, CEILING[horizon])
    if consensus != direction:
        reasons.append(f"chief direction {direction} differs from the code consensus "
                       f"({consensus or 'primaries split'})")
        value = 0
    return {"horizon": horizon, "confidence": LEVELS[max(0, min(value, 2))], "not_enough_evidence": False,
            "consensus": consensus, "reasons": reasons + notes, "trace": trace}


def for_run(run: str, directions: dict[str, str], stances: dict[str, dict[str, str]]) -> dict[str, dict[str, Any]]:
    """All three horizons for a run. stances: {role: {short, medium, long}} for fundamental, technical and news."""
    citations = citations_for_confidence(run)
    precedent = v1.precedent_counts(run)
    return {h: score(h, directions[h], {role: stances[role][h] for role in ("fundamental", "technical", "news")},
                     precedent, citations) for h in HORIZONS}
