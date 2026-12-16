"""move.py: timing, labels, states and the reversal gate. Synthetic prices and filings; no network."""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from stockdesk import common, fund, move
from stockdesk.common import ToolError

TODAY = date(2026, 11, 4)
CIK10 = "0001234567"
SESSIONS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-11-04", periods=120)]
L = len(SESSIONS) - 1


def prices(jumps: dict[int, float]):
    """SPY with small daily moves; the stock tracks SPY plus 0.5% noise, plus excess jumps on chosen sessions."""
    rng = np.random.default_rng(0)
    spy = 400 * np.exp(np.cumsum(rng.normal(0, 0.008, len(SESSIONS))))
    excess = rng.normal(0, 0.005, len(SESSIONS))
    for i, j in jumps.items():
        excess[i] += j
    stock = 50 * (spy / spy[0]) * np.exp(np.cumsum(excess))
    make = lambda c: pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c,
                                   "Volume": np.full(len(c), 1e6)}, index=SESSIONS)
    return make(stock), make(spy)


def submissions(filings: list[tuple[str, str, str]]) -> str:
    """filings: (form, acceptanceDateTime UTC, items)"""
    return json.dumps({"filings": {"recent": {
        "form": [f for f, _, _ in filings], "acceptanceDateTime": [a for _, a, _ in filings],
        "items": [i for _, _, i in filings], "accessionNumber": [f"0001234567-26-{n:06d}" for n in range(len(filings))]}}})


class Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code, self.headers = text, status, {}


@pytest.fixture
def world(monkeypatch, fixtures_dir):
    def setup(jumps, filings, sec_status=200):
        stock, spy = prices(jumps)
        monkeypatch.setattr(common, "fetch_prices", lambda t, **k: (spy if t == "SPY" else stock, "2026-11-04T22:00:00Z"))
        routes = {fund.TICKERS_URL: (fixtures_dir / "synthetic_company_tickers.json").read_text()}
        sub = submissions(filings)
        def fake_get(url, headers=None, timeout=None):
            if url in routes:
                return Resp(routes[url])
            if url == fund.SUBMISSIONS_URL.format(cik=CIK10):
                return Resp(sub, sec_status) if sec_status == 200 else Resp("gone", sec_status)
            return Resp("not found", 404)
        monkeypatch.setattr(common, "_requests_get", fake_get)
    return setup


def at(session: str, hhmm_utc: str) -> str:
    return f"{session}T{hhmm_utc}:00.000Z"


def run_move(run_id, *extra):
    return move.main(["TSTCO", "--run", run_id, *extra], today=TODAY)


def states(data):
    return {row["session"]: row["state"] for row in data["sessions"]}


# ---------------- tags ----------------

def test_bundled_tags_are_approved_complete_and_consistent():
    tags = move.load_tags()
    assert tags["approved_by"] and len(tags["items"]) == 32
    assert sorted(tags["items"]) == sorted(tags["official_items"])
    assert tags["timing"] == {"stamp_timezone": "UTC", "market_timezone": "America/New_York", "close": "16:00",
                              "non_trading_day": "next"}
    assert len(tags["source_yaml_sha256"]) == 64


def test_unapproved_or_inconsistent_tags_are_refused(monkeypatch):
    good = common.load_config("tags_8k.json")
    for broken in ({**good, "approved_by": None},
                   {**good, "items": {**good["items"], "2.03": {**good["items"]["2.03"], "group": "equity_issuance"}}}):
        monkeypatch.setattr(common, "load_config", lambda name, b=broken: json.loads(json.dumps(b)))
        with pytest.raises(ToolError) as err:
            move.load_tags()
        assert err.value.code == "bad_input"


# ---------------- timing: UTC stamps, New York close, daylight saving ----------------

@pytest.mark.parametrize("stamp, expected", [
    ("2026-01-15T21:05:00.000Z", "2026-01-16"),   # 16:05 EST, after the close
    ("2026-01-15T20:30:00.000Z", "2026-01-15"),   # 15:30 EST, market open: same session
    ("2026-07-15T20:05:00.000Z", "2026-07-16"),   # 16:05 EDT, after the close
    ("2026-07-15T19:30:00.000Z", "2026-07-15"),   # 15:30 EDT: same session
    ("2026-07-16T01:00:00.000Z", "2026-07-16"),   # 21:00 EDT on the 15th: next session
    ("2026-07-15T11:00:00.000Z", "2026-07-15"),   # 07:00 EDT, before the open
    ("2026-07-18T15:00:00.000Z", "2026-07-20"),   # Saturday: next session (Monday)
])
def test_reaction_session(stamp, expected):
    tags = move.load_tags()
    cal = ["2026-01-15", "2026-01-16", "2026-07-15", "2026-07-16", "2026-07-17", "2026-07-20"]
    assert move.reaction_session(stamp, cal, tags)[0] == expected


def test_filing_after_the_last_session_is_pending():
    assert move.reaction_session("2026-07-20T20:30:00.000Z", ["2026-07-17", "2026-07-20"], move.load_tags())[0] is None


# ---------------- labels: fixed order, old codes, unknown codes ----------------

def test_label_order_is_fixed_whatever_the_item_order():
    tags = move.load_tags()
    a = move.label_filing("2.06;2.02;9.01", tags)
    b = move.label_filing("9.01,2.02,2.06", tags)
    assert a == b and a["label"] == "2.02" and a["group"] == "earnings" and a["is_news"]


def test_old_codes_and_non_news():
    tags = move.load_tags()
    assert move.label_filing("5;7", tags)["group"] == "other_news"        # pre-2004 other events + exhibits
    assert move.label_filing("12;7", tags)["group"] == "earnings"
    assert move.label_filing("7.01;9.01", tags)["is_news"] is True        # Reg FD counts (NKE Investor Day case)
    assert move.label_filing("9.01", tags)["is_news"] is False            # exhibits alone are not news
    assert move.label_filing("5.07", tags)["is_news"] is False
    assert move.label_filing("", tags) is None
    with pytest.raises(ToolError):
        move.label_filing("1.99", tags)


# ---------------- states and the gate ----------------

def test_confirmed_news_move_turns_the_gate_off(world, run_id):
    day = SESSIONS[L - 2]
    world({L - 2: 0.08}, [("8-K", at(SESSIONS[L - 3], "21:10"), "2.02;9.01")])   # earnings after the prior close
    _, ids, data = run_move(run_id)
    assert states(data)[day] == "CONFIRMED"
    assert data["gate"]["value"] == "off" and data["gate"]["confirmed_sessions"] == [day]
    assert data["reversal_measure"]["usable"] is False


def test_big_move_without_news_keeps_the_gate_on(world, run_id):
    world({L - 1: -0.07}, [("8-K", at(SESSIONS[L - 1], "13:10"), "5.07")])   # vote results only: not news
    _, _, data = run_move(run_id)
    assert states(data)[SESSIONS[L - 1]] == "NO_NEWS_MOVE"
    assert data["gate"]["value"] == "on" and data["reversal_measure"]["usable"] is True


def test_repeat_news_within_five_sessions_is_not_new(world, run_id):
    world({L - 1: 0.08}, [("8-K", at(SESSIONS[L - 4], "13:00"), "8.01;9.01"),
                          ("8-K", at(SESSIONS[L - 1], "13:00"), "8.01;9.01")])
    _, _, data = run_move(run_id)
    assert states(data)[SESSIONS[L - 1]] == "QUIET"            # news, but not new: neither confirmed nor no-news
    assert data["gate"]["value"] == "on"


def test_reg_fd_filing_with_a_big_move_turns_the_gate_off(world, run_id):
    world({L - 2: -0.06}, [("8-K", at(SESSIONS[L - 2], "14:01"), "7.01")])   # e.g. an investor day before the open
    _, _, data = run_move(run_id)
    assert states(data)[SESSIONS[L - 2]] == "CONFIRMED" and data["gate"]["value"] == "off"


def test_confirmed_move_older_than_five_sessions_no_longer_gates(world, run_id):
    world({L - 6: 0.08}, [("8-K", at(SESSIONS[L - 6], "12:00"), "2.02;9.01")])
    _, _, data = run_move(run_id)
    assert states(data)[SESSIONS[L - 6]] == "CONFIRMED" and data["gate"]["value"] == "on"


def test_filing_after_the_last_close_is_reported_as_pending(world, run_id):
    world({}, [("8-K", at(SESSIONS[L], "21:30"), "2.02;9.01")])
    _, _, data = run_move(run_id)
    assert len(data["pending_filings"]) == 1 and data["pending_filings"][0]["group"] == "earnings"


def test_sec_unavailable_fails_closed(world, run_id):
    world({L - 1: 0.08}, [], sec_status=503)
    _, _, data = run_move(run_id)
    assert data["gate"]["value"] == "unknown" and data["reversal_measure"]["usable"] is False
    assert states(data)[SESSIONS[L - 1]] == "UNKNOWN"
    assert any(u["metric"] == "filings" for u in data["unavailable"])


def test_untagged_item_code_fails_closed(world, run_id):
    world({}, [("8-K", at(SESSIONS[L - 1], "13:00"), "1.99")])
    _, _, data = run_move(run_id)
    assert data["gate"]["value"] == "unknown" and "no tag" in data["unavailable"][0]["reason"]


def test_evidence_tiers_and_parents(world, run_id):
    world({L - 2: 0.08}, [("8-K", at(SESSIONS[L - 3], "21:10"), "2.02;9.01")])
    _, ids, data = run_move(run_id)
    entries = {e["id"]: e for e in common.list_evidence(run_id)}
    filing = next(e for e in entries.values() if e["fact"].startswith("8-K"))
    assert filing["source_tier"] == "T1" and filing["url"].startswith("https://www.sec.gov/Archives/edgar/data/1234567/")
    row = next(r for r in data["sessions"] if r["state"] == "CONFIRMED")
    state = entries[row["state_id"]]
    assert filing["id"] in state["derived_from"] and state["source_tier"] == "T2"   # weakest of T1 filing, T2 prices
    assert entries[data["gate"]["id"]]["value"] == "off"
    assert set(ids) == set(entries)


def test_same_input_in_any_order_gives_the_same_output(world, run_id, tmp_path, monkeypatch):
    filings = [("8-K", at(SESSIONS[L - 2], "13:00"), "2.06;9.01"), ("8-K", at(SESSIONS[L - 2], "14:00"), "2.02;9.01"),
               ("10-Q", at(SESSIONS[L - 5], "13:00"), ""), ("8-K", at(SESSIONS[L - 8], "21:00"), "5.02")]
    world({L - 2: 0.08}, filings)
    first = run_move(run_id)[2]
    world({L - 2: 0.08}, list(reversed(filings)))
    second = run_move(run_id)[2]
    strip = lambda d: json.dumps({k: v for k, v in d.items() if k not in ("sessions", "gate", "reversal_measure", "pending_filings")}, sort_keys=True)
    assert states(first) == states(second) and strip(first) == strip(second)
    pick = lambda d: [(f["group"], f["is_news"]) for r in d["sessions"] for f in r["filings"]]
    assert pick(first) == pick(second)
