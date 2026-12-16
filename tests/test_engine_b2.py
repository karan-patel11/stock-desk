"""B2: confidence v2 (rules and determinism), available_at and the look-ahead guard, chief questions,
unsupported_shift."""
from __future__ import annotations

import itertools
import json
import random

import pytest

from stockdesk import common
from stockdesk.common import ToolError
from stockdesk.engine import confidence as conf
from stockdesk.engine import trust

CLEAN = {"checked": 5, "uncorrected": [], "all_pass": True}
ENOUGH = {5: 40, 30: 40, 90: 40, 250: 40}


def label(h, direction, fund, tech, news="neutral", precedent=ENOUGH, citations=CLEAN):
    out = conf.score(h, direction, {"fundamental": fund, "technical": tech, "news": news}, precedent, citations)
    return out["confidence"] if not out["not_enough_evidence"] else "not enough evidence"


# ---------------- confidence v2 rules ----------------

@pytest.mark.parametrize("args, expected", [
    # agreeing primaries, no penalties: high (long capped at medium)
    (("short", "bullish", "no_data", "bullish"), "high"),          # fundamental is not a primary for short
    (("medium", "bullish", "bullish", "bullish"), "high"),
    (("long", "bullish", "bullish", "bearish"), "medium"),         # long ceiling; technical not a primary
    # a primary with no data: CAP at medium (not a penalty)
    (("medium", "bullish", "no_data", "bullish"), "medium"),
    # every primary with no data: not enough evidence
    (("short", "bullish", "bullish", "no_data"), "not enough evidence"),
    (("medium", "bearish", "no_data", "no_data"), "not enough evidence"),
    # chief direction differs from the code consensus: low
    (("medium", "bearish", "bullish", "bullish"), "low"),
    (("medium", "bullish", "bullish", "bearish"), "low"),          # primaries split: no consensus
    # news can only lower: agreement never raises, opposition lowers, thin coverage keeps
    (("short", "bullish", "no_data", "bullish", "negative"), "low"),     # medium start, one penalty
    (("short", "bullish", "no_data", "bullish", "positive"), "high"),
    (("short", "bullish", "no_data", "bullish", "insufficient_coverage"), "high"),
    (("short", "bullish", "no_data", "bullish", "no_data"), "high"),
    (("short", "neutral", "no_data", "neutral", "negative"), "high"),   # neutral is never opposed
])
def test_rules(args, expected):
    assert label(*args) == expected


def test_precedent_never_raises_and_thin_precedent_lowers():
    assert label("short", "bullish", "no_data", "bullish", precedent=None) == "low"
    assert label("short", "bullish", "no_data", "bullish", precedent={5: 2}) == "low"
    assert label("short", "bullish", "no_data", "bullish", precedent={5: 3}) == "high"


def test_uncorrected_citations_lower_and_high_needs_all_checks_passing():
    failing = {"checked": 5, "uncorrected": ["E3"], "all_pass": False}
    assert label("medium", "bullish", "bullish", "bullish", citations=failing) == "low"
    unchecked = {"checked": 0, "uncorrected": [], "all_pass": False}
    assert label("medium", "bullish", "bullish", "bullish", citations=unchecked) == "medium"
    out = conf.score("medium", "bullish", {"fundamental": "bullish", "technical": "bullish", "news": "negative"},
                     None, failing)
    assert out["confidence"] == "low" and len([r for r in out["reasons"] if "notes" not in r]) >= 3


def test_bad_inputs_raise():
    with pytest.raises(ValueError):
        label("weekly", "bullish", "bullish", "bullish")
    with pytest.raises(ValueError):
        label("short", "up", "bullish", "bullish")
    with pytest.raises(ValueError):
        label("short", "bullish", "positive", "bullish")


def test_confidence_is_deterministic():
    """Every combination of inputs, scored twice in shuffled order, gives the same result."""
    stances_a = ("bullish", "bearish", "neutral", "no_data")
    news = conf.NEWS_STANCES
    combos = list(itertools.product(conf.HORIZONS, conf.DIRECTIONS, stances_a, stances_a, news,
                                    (None, {5: 1, 30: 1, 90: 1, 250: 1}, ENOUGH),
                                    (CLEAN, {"checked": 2, "uncorrected": ["E1"], "all_pass": False})))
    first = {i: json.dumps(conf.score(c[0], c[1], {"fundamental": c[2], "technical": c[3], "news": c[4]}, c[5], c[6]),
                           sort_keys=True) for i, c in enumerate(combos)}
    order = list(range(len(combos)))
    random.Random(7).shuffle(order)
    for i in order:
        c = combos[i]
        stances = dict(reversed(list({"fundamental": c[2], "technical": c[3], "news": c[4]}.items())))
        assert json.dumps(conf.score(c[0], c[1], stances, c[5], c[6]), sort_keys=True) == first[i]
    labels = {json.loads(v)["confidence"] for v in first.values()}
    assert labels == {"low", "medium", "high", None} and len(combos) == 3 * 3 * 4 * 4 * 5 * 3 * 2


def test_for_run_leaves_user_supplied_citations_out(run_id):
    real = common.write_evidence(run_id, tool="t.py", fact="Revenue", value=1.0, unit="USD", period="2025-08-31",
                                 source="x", url="", locator="x", source_tier="T1")["id"]
    typed = common.write_evidence(run_id, tool="user", fact="User-supplied figure: 9", value="9", unit="text",
                                  period="2026-12-15", source="user", url="", locator="x",
                                  source_tier="user_supplied")["id"]
    common.append_verification(run_id, real, "1.0", "PASS", "ok")
    common.append_verification(run_id, typed, "9", "FAIL", "the user's number did not match")
    citations = conf.citations_for_confidence(run_id)
    assert citations == {"checked": 1, "uncorrected": [], "all_pass": True}
    directions = {h: "bullish" for h in conf.HORIZONS}
    stances = {"fundamental": {h: "bullish" for h in conf.HORIZONS},
               "technical": {h: "bullish" for h in conf.HORIZONS},
               "news": {h: "neutral" for h in conf.HORIZONS}}
    out = conf.for_run(run_id, directions, stances)
    # the typed number's FAIL is left out, so only "no precedent check" (no precedent in this run) lowers it
    assert {h: out[h]["confidence"] for h in conf.HORIZONS} == {"short": "low", "medium": "low", "long": "low"}
    assert all(out[h]["reasons"][0] == "no precedent check" for h in conf.HORIZONS)


# ---------------- available_at and the look-ahead guard ----------------

def test_available_at_defaults_and_derived_entries(run_id):
    a = common.write_evidence(run_id, tool="t.py", fact="A", value=1.0, unit="USD", period="2025-08-31", source="x",
                              url="", locator="x", source_tier="T1", retrieved_at="2026-12-15T10:00:00Z")
    b = common.write_evidence(run_id, tool="t.py", fact="B", value=2.0, unit="USD", period="2025-08-31", source="x",
                              url="", locator="x", source_tier="T1", retrieved_at="2026-12-15T12:00:00Z",
                              available_at="2025-10-01T20:05:00Z")
    c = common.write_evidence(run_id, tool="t.py", fact="A+B", value=3.0, unit="USD", period="2025-08-31",
                              source="x", url="", locator="x", derived_from=[a["id"], b["id"]],
                              retrieved_at="2026-12-15T09:00:00Z")
    assert a["available_at"] == "2026-12-15T10:00:00Z"
    assert b["available_at"] == "2025-10-01T20:05:00Z"
    assert c["available_at"] == "2026-12-15T10:00:00Z"   # no earlier than its latest input
    with pytest.raises(ToolError, match="available_at"):
        common.write_evidence(run_id, tool="t.py", fact="D", value=1.0, unit="USD", period="2025-08-31", source="x",
                              url="", locator="x", source_tier="T1", available_at="2025-10-01")


def test_late_and_usable(run_id):
    early = common.write_evidence(run_id, tool="t.py", fact="A", value=1.0, unit="USD", period="2025-08-31",
                                  source="x", url="", locator="x", source_tier="T1",
                                  retrieved_at="2026-12-15T10:00:00Z")
    later = common.write_evidence(run_id, tool="t.py", fact="B", value=1.0, unit="USD", period="2025-08-31",
                                  source="x", url="", locator="x", source_tier="T1",
                                  retrieved_at="2026-12-16T10:00:00Z")
    as_of = "2026-12-15T21:00:00Z"
    assert trust.late(early, as_of) is None and "after the run's as-of" in trust.late(later, as_of)
    assert "no available_at" in trust.late({"id": "E1"}, as_of)
    assert trust.late({"id": "E1", "retrieved_at": "2026-12-15T09:00:00Z"}, as_of) is None   # pre-B2 ledgers
    assert trust.usable(run_id, [early["id"], later["id"], "E99"], as_of) == [early["id"]]


# ---------------- chief questions and stance shifts ----------------

@pytest.fixture
def cited(run_id):
    return run_id, common.write_evidence(run_id, tool="t.py", fact="Revenue", value=1.0, unit="USD",
                                         period="2025-08-31", source="x", url="", locator="x",
                                         source_tier="T1")["id"]


def test_questions(cited):
    run, eid = cited
    one = json.dumps({"questions": [{"target": "Iris", "question": "Does the trend hold?", "cites": [eid]}]})
    assert trust.parse_questions(run, one) == [{"target": "technical", "question": "Does the trend hold?",
                                                "cites": [eid]}]
    assert trust.parse_questions(run, '{"questions": []}') == []
    for text, message in [
        ('{"questions": []}', "at least one question"),
    ]:
        with pytest.raises(ToolError, match=message):
            trust.parse_questions(run, text, required=True)
    for raw, message in [
        ({"questions": [{"target": "technical", "question": "q", "cites": []}] * 4}, "0 to 3"),
        ({"questions": [{"target": "chief", "question": "q", "cites": []}]}, "target"),
        ({"questions": [{"target": "news", "question": "Should we buy?", "cites": []}]}, "advice"),
        ({"questions": [{"target": "news", "question": "q", "cites": ["E404"]}]}, "unknown ID"),
    ]:
        with pytest.raises(ToolError, match=message):
            trust.parse_questions(run, json.dumps(raw))


def test_primaries_disagree():
    stances = {"fundamental": {"short": "bearish", "medium": "bullish", "long": "bullish"},
               "technical": {"short": "bullish", "medium": "bearish", "long": "no_data"},
               "news": {"short": "negative", "medium": "positive", "long": "neutral"}}
    assert trust.primaries_disagree("medium", stances)
    assert not trust.primaries_disagree("short", stances)    # one primary for short
    assert not trust.primaries_disagree("long", stances)


def test_unsupported_shift():
    r1 = {"short": "bullish", "medium": "neutral", "long": "bullish"}
    moved = dict(r1, medium="bullish")
    assert trust.unsupported_shift(r1, moved, ["E1", "E2"], ["E2"])          # changed, nothing new cited
    assert not trust.unsupported_shift(r1, moved, ["E1"], ["E1", "E7"])     # changed on new evidence
    assert not trust.unsupported_shift(r1, dict(r1), ["E1"], [])             # no change
    assert not trust.unsupported_shift(r1, None, ["E1"], [])                 # no round-2 stance


# ---------------- unrated sources (DECISIONS A16) ----------------

def _write(run, tier, value=12_400_000_000, unit="USD", fact="Revenue, NKE quarterly", tool="news.py"):
    return common.write_evidence(run, tool=tool, fact=fact, value=value, unit=unit, period="2025-06-01/2025-08-31",
                                 source="x", url="", locator="x", source_tier=tier)["id"]


def test_unrated_backs_events_only(run_id):
    eid = _write(run_id, "unrated")
    fact = trust.validate_claims([{"type": "fact", "text": "Revenue 12.40B", "value": "12.40B", "unit": "USD",
                                   "family": "revenue", "period": "2025-06-01/2025-08-31", "cite": eid}])[0]
    [result] = trust.check_claim(run_id, fact)
    assert result["status"] == "FAIL" and result["code"] == "wrong_fact"
    assert result["reason"].startswith("wrong_fact: unrated source")
    event = trust.validate_claims([{"type": "event", "text": "Nike reported results", "cite": eid}])[0]
    assert [r for r in trust.check_claim(run_id, event) if r["status"] == "FAIL"] == []


def test_unrated_figure_in_prose_fails_with_the_reason(run_id):
    eid = _write(run_id, "unrated")
    out = trust.check_report(run_id, f"Revenue was 12.40B [{eid}].")
    assert out["result"] == "FAIL"
    assert [r["reason"].split(":")[0:2] for r in out["failures"]] == [["wrong_fact", " unrated source"]]
    t1 = _write(run_id, "T1")
    assert trust.check_report(run_id, f"Revenue was 12.40B [{t1}].")["result"] == "PASS"


def test_unrated_is_never_a_proof(run_id):
    ids = [_write(run_id, "T1"), _write(run_id, "T1"), _write(run_id, "unrated")]
    for eid in ids:
        common.append_verification(run_id, eid, "12.40B", "PASS", "ok")
    verdict = {"horizons": {h: {"direction": "neutral", "why": "Mixed"} for h in conf.HORIZONS}, "proofs": ids,
               "flips": [{"kind": "narrative", "text": "Guidance changes"}], "disagreement": ""}
    with pytest.raises(ToolError, match="unrated source"):
        trust.parse_verdict(run_id, json.dumps(verdict))


def test_unrated_and_untiered_entries_never_move_confidence(run_id):
    t1, unrated = _write(run_id, "T1"), _write(run_id, "unrated")
    common.append_verification(run_id, t1, "12.40B", "PASS", "ok")
    common.append_verification(run_id, unrated, "9.9B", "FAIL", "wrong_fact: test")
    assert conf.citations_for_confidence(run_id) == {"checked": 1, "uncorrected": [], "all_pass": True}
    assert trust.fact_support({"id": "E1"}).startswith("unrated source")   # a ledger older than tiers
    assert trust.fact_support({"id": "E1", "source_tier": "company_statement"}).startswith("source tier company")
    assert trust.fact_support({"id": "E1", "source_tier": "T4"}) is None


def test_remy_still_lowers_confidence_while_headlines_are_unrated(run_id):
    """DECISIONS A21: unrated citations are left out of the checks, but an opposing news stance still lowers."""
    headline = _write(run_id, "unrated", value="Test Footwear cuts guidance", unit="text",
                      fact="News article: Test Footwear cuts guidance")
    common.append_verification(run_id, headline, "", "PASS", "event claim")
    directions = {h: "bullish" for h in conf.HORIZONS}
    stances = {"fundamental": {h: "bullish" for h in conf.HORIZONS},
               "technical": {h: "bullish" for h in conf.HORIZONS},
               "news": {h: "neutral" for h in conf.HORIZONS}}
    calm = conf.for_run(run_id, directions, stances)
    stances["news"] = {h: "negative" for h in conf.HORIZONS}
    opposed = conf.for_run(run_id, directions, stances)
    for h in conf.HORIZONS:
        assert "news disagrees" in opposed[h]["reasons"] and "news disagrees" not in calm[h]["reasons"]
        assert conf.LEVELS.index(opposed[h]["confidence"]) <= conf.LEVELS.index(calm[h]["confidence"])
