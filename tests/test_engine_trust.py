"""engine/trust.py: typed claims (A4 / C1) as the primary check, text-matching fact binding as the prose fallback."""
from __future__ import annotations

import json

import pytest

from stockdesk import common
from stockdesk.common import ToolError
from stockdesk.engine import trust

Q = "2025-06-01/2025-08-31"


def put(run, fact, value, unit, period=Q, tier="T1"):
    return common.write_evidence(run, tool="t.py", fact=fact, value=value, unit=unit, period=period,
                                 source="fixture", url="https://data.sec.gov/x", locator="loc",
                                 source_tier=tier)["id"]


@pytest.fixture
def ledger(run_id):
    ids = {
        "revenue": put(run_id, "Revenue, NKE quarterly", 12_400_000_000, "USD"),
        "net_income": put(run_id, "Net income, NKE quarterly", 1_100_000_000, "USD"),
        "gross_margin": put(run_id, "Gross margin, NKE quarterly", 0.432, "ratio"),
        "rsi": put(run_id, "RSI(14) (NKE)", 61.4, "index", period="2026-12-11"),
        "headline": put(run_id, "News article: Up 17% Off Its 52-Week Low", "Up 17% Off Its 52-Week Low", "text",
                        period="2026-12-10", tier="unrated"),
        "debt": put(run_id, "LongTermDebtNoncurrent, NKE", 7_900_000_000, "USD"),
        "events": put(run_id, "Precedent event date for NKE", "2025-06-26", "date", period="2025-06-26"),
    }
    return run_id, ids


def fact(cite, value="12.4B", unit="USD", family="revenue", period=Q, text=None):
    return {"type": "fact", "text": text or f"Revenue was {value} [{cite}]", "value": value, "unit": unit,
            "family": family, "period": period, "cite": cite}


def check(run, claim):
    return trust.check_claims(run, trust.validate_claims([claim]))


def codes(results):
    return [r["code"] for r in results if r["status"] == "FAIL"]


# ---------------- schema ----------------

@pytest.mark.parametrize("raw, message", [
    ("not a list", "list"),
    ([], "list"),
    ([{"type": "opinion", "text": "x"}], "type"),
    ([{"type": "fact", "text": "x", "value": "1.2B", "unit": "USD", "period": Q, "cite": "E1"}], "family"),
    ([{"type": "fact", "text": "x", "value": "1.2B", "unit": "USD", "family": "vibes", "period": Q, "cite": "E1"}],
     "unknown family"),
    ([{"type": "fact", "text": "x", "value": "1.2B", "unit": "USD", "family": "revenue", "period": Q,
       "cite": ["E1", "E2"]}], "exactly one"),
    ([{"type": "fact", "text": "x", "value": True, "unit": "USD", "family": "revenue", "period": Q, "cite": "E1"}],
     "value"),
    ([{"type": "event", "text": "Filed an 8-K"}], "cite its source"),
    ([{"type": "analysis", "text": "x", "cite": "12"}], "evidence ID"),
])
def test_schema_fails_closed(raw, message):
    with pytest.raises(ToolError) as err:
        trust.validate_claims(raw)
    assert err.value.code == "bad_output" and message in str(err.value)


def test_parse_claims_reads_a_fenced_json_reply():
    reply = 'Here you go:\n```json\n{"claims": [{"type": "analysis", "text": "Demand is soft.", "cite": "E3"}]}\n```'
    assert trust.parse_claims(reply) == [{"type": "analysis", "text": "Demand is soft.", "cite": ["E3"]}]


# ---------------- fact binding: value, unit, family, period ----------------

def test_matching_fact_passes(ledger):
    run, ids = ledger
    results = check(run, fact(ids["revenue"]))
    assert [r["status"] for r in results] == ["PASS"]


@pytest.mark.parametrize("value, code", [("12.9B", "off_small"), ("15.0B", "off_large"), ("12.4M", "unit_swap")])
def test_value_failures_are_typed(ledger, value, code):
    run, ids = ledger
    assert codes(check(run, fact(ids["revenue"], value=value))) == [code]


def test_percent_written_as_plain_number_is_a_unit_swap(ledger):
    run, ids = ledger
    claim = fact(ids["gross_margin"], value="43.2", unit="ratio", family="gross_margin", text="Gross margin 43.2")
    assert codes(check(run, claim)) == ["unit_swap"]


def test_declared_unit_must_equal_the_entry_unit(ledger):
    run, ids = ledger
    assert codes(check(run, fact(ids["revenue"], unit="ratio"))) == ["unit_swap"]


def test_right_value_wrong_family_is_wrong_fact(ledger):
    run, ids = ledger
    claim = fact(ids["net_income"], value="1.1B", family="revenue", text="Revenue was 1.1B")
    results = check(run, claim)
    assert codes(results) == ["wrong_fact"] and "net_income" in results[0]["reason"]


def test_entry_with_no_known_family_fails_closed(ledger):
    run, ids = ledger
    claim = fact(ids["rsi"], value="61.4", unit="index", family="rsi", period="2026-12-11", text="RSI 61.4")
    assert codes(check(run, claim)) == []          # rsi is known
    run_id = run
    odd = put(run_id, "Shares repurchased, NKE", 1_000_000.0, "shares")
    claim = fact(odd, value="1.0M", unit="shares", family="volume", text="Bought back 1.0M")
    assert codes(check(run, claim)) == ["wrong_fact"]


def test_text_entry_can_never_back_a_fact(ledger):
    run, ids = ledger
    claim = fact(ids["headline"], value="17%", unit="text", family="low52", period="2026-12-10", text="Up 17%")
    assert codes(check(run, claim)) == ["wrong_fact"]


@pytest.mark.parametrize("period", ["2024-06-01/2024-08-31", "2025-09-01", "Q1 FY26", "2025-08-31/2025-06-01"])
def test_period_must_overlap(ledger, period):
    run, ids = ledger
    assert codes(check(run, fact(ids["revenue"], period=period))) == ["wrong_period"]


def test_overlapping_period_passes(ledger):
    run, ids = ledger
    assert codes(check(run, fact(ids["revenue"], period="2025-08-31"))) == []


def test_missing_id(ledger):
    run, _ = ledger
    assert codes(check(run, fact("E999"))) == ["missing_id"]


def test_extra_figure_in_a_fact_text_is_uncited(ledger):
    run, ids = ledger
    claim = fact(ids["revenue"], text=f"Revenue was 12.4B [{ids['revenue']}], up 8.1%")
    assert codes(check(run, claim)) == ["uncited"]


# ---------------- event and analysis claims ----------------

def test_analysis_with_a_figure_fails_and_event_item_numbers_do_not(ledger):
    run, ids = ledger
    analysis = {"type": "analysis", "text": "Margins look about 43.2% to me", "cite": ids["gross_margin"]}
    event = {"type": "event", "text": "NKE filed an 8-K item 2.02 on 2025-06-26", "cite": ids["events"]}
    assert codes(check(run, analysis)) == ["uncited"]
    assert codes(check(run, event)) == []


def test_event_citing_a_missing_id(ledger):
    run, _ = ledger
    assert codes(check(run, {"type": "event", "text": "An 8-K was filed", "cite": "E404"})) == ["missing_id"]


def test_advice_in_a_claim(ledger):
    run, ids = ledger
    assert codes(check(run, {"type": "analysis", "text": "A strong buy here", "cite": ids["revenue"]})) == ["advice"]


# ---------------- check_report: claims mode ----------------

def test_claims_mode_flags_undeclared_prose_figures(ledger):
    run, ids = ledger
    claims = trust.validate_claims([fact(ids["revenue"])])
    prose = f"Revenue was 12.4B [{ids['revenue']}] and margins were 43.2%."
    out = trust.check_report(run, prose, claims)
    assert out["mode"] == "claims" and out["result"] == "FAIL"
    assert [(r["code"], r["claim"]) for r in out["failures"]] == [("uncited", "43.2%")]


def test_claims_mode_pass_is_logged_and_a_later_failure_wins(ledger):
    run, ids = ledger
    good = trust.validate_claims([fact(ids["revenue"])])
    assert trust.check_report(run, f"Revenue was 12.4B [{ids['revenue']}].", good)["result"] == "PASS"
    assert common.latest_verifications(run)[ids["revenue"]]["result"] == "PASS"
    assert common.latest_verifications(run)[common.ADVICE_ID]["result"] == "PASS"
    bad = trust.validate_claims([fact(ids["revenue"]), fact(ids["revenue"], value="15.0B")])
    out = trust.check_report(run, "Revenue moved.", bad)
    assert codes(out["failures"]) == ["off_large"]
    assert common.latest_verifications(run)[ids["revenue"]]["result"] == "FAIL"


def test_claims_mode_advice_in_prose(ledger):
    run, ids = ledger
    out = trust.check_report(run, "You should sell.", trust.validate_claims([fact(ids["revenue"])]))
    assert codes(out["failures"]) == ["advice"]
    assert common.latest_verifications(run)[common.ADVICE_ID]["result"] == "FAIL"


# ---------------- check_report: prose fallback ----------------

def test_prose_fallback_types_value_failures(ledger):
    run, ids = ledger
    out = trust.check_report(run, f"Revenue was 12.9B [{ids['revenue']}].")
    assert out["mode"] == "prose" and codes(out["failures"]) == ["off_small"]


def test_prose_fallback_binds_the_fact_family(ledger):
    run, ids = ledger
    out = trust.check_report(run, f"Revenue was 1.1B [{ids['net_income']}].")
    assert codes(out["failures"]) == ["wrong_fact"]
    assert common.latest_verifications(run)[ids["net_income"]]["result"] == "FAIL"


def test_every_failure_reason_is_typed(ledger):
    run, ids = ledger
    prose = f"Revenue 12.9B [{ids['revenue']}], 3.3B [E77], 5.5B, buy."
    claims = trust.validate_claims([fact(ids["revenue"], value="15.0B"), fact(ids["revenue"], period="2020-01-01")])
    for out in (trust.check_report(run, prose), trust.check_report(run, prose, claims)):
        assert out["failures"] and all(r["code"] in trust.FAILURE_REASONS for r in out["failures"])
        assert all(r["reason"].startswith(r["code"] + ":") for r in out["failures"])


# ---------------- entry families ----------------

@pytest.mark.parametrize("fact_text, value, expected", [
    ("News article: Up 17% Off Its 52-Week Low", "Up 17% Off Its 52-Week Low", None),
    ("LongTermDebtNoncurrent", 1.0, "debt_noncurrent"),
    ("LongTermDebtCurrent", 1.0, "debt_current"),
    ("Excess return of NKE vs XLY, 8-K 2.02 on 2025-06-26, 5 sessions", -0.03, "excess_return"),
    ("Mean excess return of NKE vs XLY", -0.03, "mean_excess_return"),
    ("NKE return", 0.01, "return"),
    ("Volume vs 20-day average (NKE)", 1.8, "volume_ratio"),
    ("Latest volume (NKE)", 9e6, "volume"),
    ("Gross margin change YoY", -0.02, "gross_margin"),
])
def test_entry_family(fact_text, value, expected):
    assert trust.entry_family({"fact": fact_text, "value": value}) == expected


def test_engine_modules_import():
    from stockdesk.engine import adapters, events  # noqa: F401
    assert len(events.TYPES) == 14
    assert json.dumps(trust.FAILURE_REASONS)
