"""B2 gate: the fault-injection suite. Every fault type is injected into every clean claim (and into prose, events,
analyses and verdicts); the trust layer must flag 100% of them, on the injected item and with the expected failure
code, and raise 0 false alarms on the clean fixtures."""
from __future__ import annotations

import copy
import json

import pytest

from stockdesk import common
from stockdesk.common import ToolError
from stockdesk.engine import trust

AS_OF = "2026-12-15T21:00:00Z"
BEFORE = "2026-12-15T20:00:00Z"
AFTER = "2026-12-16T14:30:00Z"
Q = "2025-06-01/2025-08-31"
Q_EARLIER = "2023-06-01/2023-08-31"

# (fact, value, unit, family, period). Facts use the wording the real tools write.
LEDGER = [
    ("Revenue, NKE quarterly", 12_400_000_000, "USD", "revenue", Q),
    ("Net income, NKE quarterly", 1_050_000_000, "USD", "net_income", Q),
    ("Gross margin, NKE quarterly", 0.432, "ratio", "gross_margin", Q),
    ("Operating margin, NKE quarterly", 0.081, "ratio", "operating_margin", Q),
    ("Diluted EPS, NKE quarterly", 0.70, "USD/share", "eps", Q),
    ("LongTermDebtNoncurrent, NKE", 7_900_000_000, "USD", "debt_noncurrent", Q),
    ("RSI(14) (NKE)", 61.4, "index", "rsi", "2026-12-12"),
    ("SMA200 (NKE)", 74.25, "USD", "sma200", "2026-12-12"),
    ("Volume vs 20-day average (NKE)", 1.83, "x", "volume_ratio", "2026-12-12"),
    ("Latest volume (NKE)", 9_120_000, "shares", "volume", "2026-12-12"),
    ("Excess return of NKE vs XLY, 8-K 2.02 on 2025-06-26, 5 sessions", -0.031, "ratio", "excess_return",
     "2025-06-26/2025-07-03"),
    ("Average news tone, query 'Nike', last 90 days", -1.2, "tone", "tone", "2026-09-16/2026-12-15"),
]


def show(value: float, unit: str) -> str:
    """How an analyst displays a stored value (always within verify.py's rounding tolerance)."""
    if unit == "ratio":
        return f"{value * 100:.1f}%"
    if unit == "USD":
        return f"{value / 1e9:.2f}B" if abs(value) >= 1e9 else f"${value:.2f}"
    if unit == "USD/share":
        return f"${value:.2f}"
    if unit == "x":
        return f"{value:.2f}x"
    if unit == "shares":
        return f"{value / 1e6:.2f}M"
    return f"{value:.1f}"


def swapped(value: float, unit: str) -> str:
    """The same digits in the wrong unit or scale."""
    if unit == "ratio":
        return f"{value * 100:.1f}"                  # 43.2% written as 43.2
    if unit == "USD":
        return f"{value / 1e6:.2f}B" if abs(value) >= 1e9 else f"${value * 100:.2f}"  # 12.40B as 12,400B
    if unit == "USD/share":
        return f"${value * 100:.2f}"                 # dollars as cents
    if unit == "x":
        return f"{value * 100:.0f}%"                 # 1.83x as 183%
    if unit == "shares":
        return f"{value / 1e3:.2f}M"                 # 9.12M as 9,120M
    return f"{value * 100:.1f}"


@pytest.fixture
def desk(run_id):
    ids = []
    for fact, value, unit, family, period in LEDGER:
        ids.append(common.write_evidence(run_id, tool="t.py", fact=fact, value=value, unit=unit, period=period,
                                         source="fixture", url="", locator="loc", source_tier="T1",
                                         retrieved_at=BEFORE)["id"])
    headline = common.write_evidence(run_id, tool="news.py", fact="News article: Nike names new CFO",
                                     value="Nike names new CFO", unit="text", period="2026-12-10", source="GDELT",
                                     url="", locator="loc", source_tier="unrated", retrieved_at=BEFORE)["id"]
    claims = []
    for eid, (fact, value, unit, family, period) in zip(ids, LEDGER):
        shown = show(value, unit)
        claims.append({"type": "fact", "text": f"{fact.split(',')[0]} {shown} [{eid}]", "value": shown,
                       "unit": unit, "family": family, "period": period, "cite": eid})
    claims.append({"type": "event", "text": "Nike named a new CFO", "cite": headline})
    claims.append({"type": "analysis", "text": "Margins recovered while debt stayed flat", "cite": ids[2]})
    return run_id, ids, headline, trust.validate_claims(claims)


def prose(claims):
    return "\n".join(c["text"] for c in claims)


def fails(results):
    return [r for r in results if r["status"] == "FAIL"]


def late_copy(run, eid):
    entry = common.read_evidence(run, eid)
    return common.write_evidence(run, tool="t.py", fact=entry["fact"], value=entry["value"], unit=entry["unit"],
                                 period=entry["period"], source="fixture", url="", locator="loc", source_tier="T1",
                                 retrieved_at=AFTER)["id"]


def unrated_copy(run, eid):
    entry = common.read_evidence(run, eid)
    return common.write_evidence(run, tool="news.py", fact=entry["fact"], value=entry["value"], unit=entry["unit"],
                                 period=entry["period"], source="an unrated publisher", url="", locator="loc",
                                 source_tier="unrated", retrieved_at=BEFORE)["id"]


def user_copy(run, eid):
    entry = common.read_evidence(run, eid)
    return common.write_evidence(run, tool="user", fact=entry["fact"], value=entry["value"], unit=entry["unit"],
                                 period=entry["period"], source="typed by the user", url="", locator="interjection",
                                 source_tier="user_supplied", retrieved_at=BEFORE)["id"]


def other_entry(ids, claim):
    """Another entry with the same unit and a different value (a wrong ID that keeps the figure)."""
    mine = next(row for eid, row in zip(ids, LEDGER) if eid == claim["cite"])
    for eid, row in zip(ids, LEDGER):
        if eid != claim["cite"] and row[2] == mine[2] and show(row[1], row[2]) != claim["value"]:
            return eid
    return None


def fact_faults(run, ids, claim):
    """(name, mutated claim, expected code or None for "any failure")."""
    eid = claim["cite"]
    value, unit = next((row[1], row[2]) for e, row in zip(ids, LEDGER) if e == eid)
    family = claim["family"]
    out = [
        ("off_small", dict(claim, value=next(show(value * f, unit) for f in (1.04, 1.06, 1.08)
                                             if show(value * f, unit) != claim["value"])), "off_small"),
        ("off_large", dict(claim, value=show(value * 1.3, unit)), "off_large"),
        ("unit_swap", dict(claim, value=swapped(value, unit)), "unit_swap"),
        ("wrong_family", dict(claim, family="eps" if family != "eps" else "revenue"), "wrong_fact"),
        ("wrong_period", dict(claim, period=Q_EARLIER if "/" in claim["period"] else "2024-12-12"), "wrong_period"),
        ("missing_id", dict(claim, cite="E9999"), "missing_id"),
        ("look_ahead", dict(claim, cite=late_copy(run, eid)), "missing_id"),
        ("user_supplied", dict(claim, cite=user_copy(run, eid)), "wrong_fact"),
        ("unrated", dict(claim, cite=unrated_copy(run, eid)), "wrong_fact"),
        ("uncited", dict(claim, text=claim["text"] + ", up 3.3% on the year"), "uncited"),
        ("advice", dict(claim, text=claim["text"] + ". A strong buy."), "advice"),
    ]
    wrong = other_entry(ids, claim)
    if wrong:
        out.append(("wrong_id", dict(claim, cite=wrong), None))
    return out


def test_clean_fixtures_raise_no_false_alarms(desk):
    run, _, _, claims = desk
    results = trust.check_claims(run, claims, as_of=AS_OF)
    assert fails(results) == []
    assert sum(r["status"] == "PASS" for r in results) == len(LEDGER)
    report = trust.check_report(run, prose(claims), claims, as_of=AS_OF)
    assert report["result"] == "PASS" and report["failures"] == []


def test_every_injected_fault_is_detected(desk, capsys):
    run, ids, headline, claims = desk
    tally: dict[str, list[int]] = {}
    misses = []
    clean_alarms = 0
    for index, claim in enumerate(claims):
        if claim["type"] != "fact":
            continue
        for name, mutated, expected in fact_faults(run, ids, claim):
            variant = copy.deepcopy(claims)
            variant[index] = trust.validate_claims([mutated])[0]
            results = trust.check_claims(run, variant, as_of=AS_OF)
            on_target = fails(trust.check_claim(run, variant[index], as_of=AS_OF))
            caught = bool(on_target) and (expected is None or expected in {r["code"] for r in on_target})
            elsewhere = [r for r in fails(results) if r not in on_target]
            clean_alarms += len(elsewhere)
            tally.setdefault(name, [0, 0])
            tally[name][0] += caught
            tally[name][1] += 1
            if not caught:
                misses.append((name, claim["family"], [r["reason"] for r in on_target]))
    print("\nfault injection (typed fact claims):")
    for name, (hit, total) in sorted(tally.items()):
        print(f"  {name:14s} {hit}/{total}")
    total = sum(t for _, t in tally.values())
    assert not misses, misses
    assert clean_alarms == 0
    assert total >= 130


@pytest.mark.parametrize("fault", ["missing", "late", "user_supplied"])
def test_event_faults(desk, fault):
    run, ids, headline, _ = desk
    cite = {"missing": "E9999", "late": late_copy(run, headline), "user_supplied": user_copy(run, headline)}[fault]
    expected = {"missing": "missing_id", "late": "missing_id", "user_supplied": "wrong_fact"}[fault]
    claim = trust.validate_claims([{"type": "event", "text": "Nike named a new CFO", "cite": cite}])[0]
    assert [r["code"] for r in fails(trust.check_claim(run, claim, as_of=AS_OF))] == [expected]


def test_analysis_faults(desk):
    run, ids, _, _ = desk
    for text, code in [("Margins look near 43.2% to me", "uncited"), ("Time to sell the rally", "advice")]:
        claim = trust.validate_claims([{"type": "analysis", "text": text, "cite": ids[2]}])[0]
        assert [r["code"] for r in fails(trust.check_claim(run, claim, as_of=AS_OF))] == [code]
    late = trust.validate_claims([{"type": "analysis", "text": "Margins recovered", "cite": late_copy(run, ids[2])}])
    assert [r["code"] for r in fails(trust.check_claim(run, late[0], as_of=AS_OF))] == ["missing_id"]


@pytest.mark.parametrize("extra, code", [("Margins were 41.0% a year ago.", "uncited"),
                                         ("We would buy here.", "advice")])
def test_prose_faults_in_claims_mode(desk, extra, code):
    run, _, _, claims = desk
    out = trust.check_report(run, prose(claims) + "\n" + extra, claims, as_of=AS_OF)
    assert [r["code"] for r in out["failures"]] == [code]


def test_prose_fallback_faults(desk):
    run, ids, _, _ = desk
    clean = f"Revenue was 12.40B [{ids[0]}] and gross margin 43.2% [{ids[2]}]."
    assert trust.check_report(run, clean, as_of=AS_OF)["result"] == "PASS"
    for text, code in [
        (f"Revenue was 12.90B [{ids[0]}].", "off_small"),
        (f"Revenue was 16.00B [{ids[0]}].", "off_large"),
        (f"Revenue was 12.40M [{ids[0]}].", "unit_swap"),
        (f"Net income was 12.40B [{ids[0]}].", "wrong_fact"),
        (f"In 2023 revenue was 12.40B [{ids[0]}].", "wrong_period"),
        ("Revenue was 12.40B [E9999].", "missing_id"),
        (f"Revenue was 12.40B [{late_copy(run, ids[0])}].", "missing_id"),
        ("Revenue was 12.40B.", "uncited"),
        (f"Revenue was 12.40B [{ids[0]}], a buy.", "advice"),
    ]:
        out = trust.check_report(run, text, as_of=AS_OF)
        assert code in {r["code"] for r in out["failures"]}, (text, out["failures"])


# ---------------- verdict faults ----------------

@pytest.fixture
def verified(desk):
    run, ids, headline, claims = desk
    assert trust.check_report(run, prose(claims), claims, as_of=AS_OF)["result"] == "PASS"
    return run, ids, headline


def verdict_json(ids, **change):
    obj = {"horizons": {h: {"direction": "bullish", "why": f"Margins recovered [{ids[2]}]"}
                        for h in ("short", "medium", "long")},
           "proofs": [ids[0], ids[2], ids[6]],
           "flips": [{"kind": "metric_threshold", "text": "Gross margin falls back below the year-ago level",
                      "ref": ids[2]}],
           "disagreement": "Technical is neutral on the long horizon."}
    obj.update(change)
    return json.dumps(obj)


def test_clean_verdict_parses_and_builds_a_valid_payload(verified):
    run, ids, _ = verified
    parsed = trust.parse_verdict(run, verdict_json(ids), as_of=AS_OF)
    conf = {h: {"confidence": "medium", "not_enough_evidence": False} for h in ("short", "medium", "long")}
    payload = trust.verdict_payload(run, parsed, conf, "medium")
    assert payload["headline"] == "Medium term: bullish (medium confidence)"
    assert payload["advice_scan"] == {"checked": True, "matches": []}
    assert payload["disclaimer"] == "Research only, not financial advice."
    assert payload["citations"]["verified"] == payload["citations"]["total"] == len(LEDGER)


def verdict_faults(run, ids, headline):
    unchecked = common.write_evidence(run, tool="t.py", fact="Revenue, NKE annual", value=51e9, unit="USD",
                                      period="2024-06-01/2025-05-31", source="fixture", url="", locator="loc",
                                      source_tier="T1", retrieved_at=BEFORE)["id"]
    failing = ids[1]
    common.append_verification(run, failing, "9.9B", "FAIL", "report: off_large: test")
    user = user_copy(run, ids[0])
    common.append_verification(run, user, "12.40B", "PASS", "report: test")
    late = late_copy(run, ids[0])
    common.append_verification(run, late, "12.40B", "PASS", "report: test")
    h = {"short": {"direction": "bullish", "why": "ok"}, "medium": {"direction": "bullish", "why": "ok"},
         "long": {"direction": "bullish", "why": "ok"}}
    return [
        ("unknown proof", {"proofs": [ids[0], ids[2], "E9999"]}),
        ("unchecked proof", {"proofs": [ids[0], ids[2], unchecked]}),
        ("failing proof", {"proofs": [ids[0], ids[2], failing]}),
        ("user proof", {"proofs": [ids[0], ids[2], user]}),
        ("late proof", {"proofs": [ids[0], ids[2], late]}),
        ("duplicate proofs", {"proofs": [ids[0], ids[0], ids[2]]}),
        ("two proofs", {"proofs": [ids[0], ids[2]]}),
        ("advice in why", {"horizons": dict(h, short={"direction": "bullish", "why": "A buy on margins"})}),
        ("number in why", {"horizons": dict(h, long={"direction": "bullish", "why": "Revenue hit 12.4B"})}),
        ("bad direction", {"horizons": dict(h, medium={"direction": "up", "why": "ok"})}),
        ("missing horizon", {"horizons": {"short": h["short"], "medium": h["medium"]}}),
        ("bad flip kind", {"flips": [{"kind": "vibes", "text": "x", "ref": ids[2]}]}),
        ("flip without ref", {"flips": [{"kind": "metric_threshold", "text": "Margins fall"}]}),
        ("flip ref late", {"flips": [{"kind": "event", "text": "Guidance cut", "ref": late}]}),
        ("no flips", {"flips": []}),
        ("number in flip", {"flips": [{"kind": "metric_threshold", "text": "Margin under 40.0%", "ref": ids[2]}]}),
        ("advice in disagreement", {"disagreement": "Iris says sell."}),
    ]


def test_every_verdict_fault_is_refused(verified, capsys):
    run, ids, headline = verified
    faults = verdict_faults(run, ids, headline)
    caught = 0
    for name, change in faults:
        try:
            trust.parse_verdict(run, verdict_json(ids, **change), as_of=AS_OF)
        except ToolError as exc:
            assert exc.code == "bad_output"
            caught += 1
        else:
            pytest.fail(f"verdict fault not refused: {name}")
    print(f"\nfault injection (verdicts): {caught}/{len(faults)}")
    assert trust.parse_verdict(run, verdict_json(ids), as_of=AS_OF)   # and the clean one still passes
