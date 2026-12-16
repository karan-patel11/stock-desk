"""B3: connectors. One synthetic world (SEC submissions with 8-K, 13D/13G and 10-K filings, companyfacts, a 10-K
document, GDELT, prices) behind the network fakes; no real requests."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from stockdesk import common, deals, filings, fund, news, precedent
from stockdesk.common import ToolError
from stockdesk.engine import connectors, events

NOW = datetime(2026, 11, 4, 22, 0, tzinfo=timezone.utc)
CIK10, CIK = "0001234567", "1234567"
SESSIONS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-11-04", periods=620)]
DOC = "tstco-20260531.htm"

# (form, acceptanceDateTime UTC, items, primaryDocument, reportDate)
FILINGS = [
    ("8-K", "2024-06-27T20:05:00.000Z", "2.02;9.01", "", ""),      # after the close: next session
    ("8-K", "2024-09-26T13:00:00.000Z", "2.02;9.01", "", ""),      # before the open: same session
    ("8-K", "2024-12-19T21:10:00.000Z", "2.02", "", ""),
    ("8-K", "2025-03-20T20:30:00.000Z", "2.02;7.01;9.01", "", ""),
    ("8-K", "2025-06-26T20:15:00.000Z", "2.02", "", ""),
    ("8-K", "2025-09-25T20:15:00.000Z", "2.02", "", ""),
    ("8-K", "2025-11-03T12:00:00.000Z", "1.01;9.01", "", ""),      # a deal
    ("SC 13G/A", "2026-02-10T16:00:00.000Z", "", "", ""),          # a stake
    ("10-K", "2026-07-24T20:30:00.000Z", "", DOC, "2026-05-31"),
    ("8-K", "2026-08-20T20:00:00.000Z", "5.02", "", ""),           # neither
    ("SCHEDULE 13D", "2026-10-01T15:00:00.000Z", "", "", ""),      # a stake, post-2024 form name
]
RISK = " ".join(["Tariffs on imported footwear could raise our costs and reduce our margins."] * 60)
SEGMENT = " ".join(["The company reports two segments, North America and International, by region."] * 40)
TENK_HTML = f"""<html><head><style>p {{color: red}}</style></head><body>
<p>Table of Contents</p><p>Item 1A. Risk Factors 12</p><p>Item 1B. Unresolved Staff Comments 20</p>
<p>Item 1. Business</p><p>We sell footwear across our reportable segments in many regions.</p>
<p>Item 1A. Risk Factors</p><p>{RISK}</p>
<p>Item 1B. Unresolved Staff Comments</p><p>None.</p>
<p>Item 8. Financial Statements</p>
<p>Note 12. Segment Information</p><p>{SEGMENT}</p>
<p>Note 13. Subsequent Events</p><p>None.</p></body></html>"""
ARTICLES = {"articles": [
    {"url": "https://www.reuters.com/a", "title": "Test Footwear results beat as tariffs weigh",
     "seendate": "20261103T140000Z", "domain": "reuters.com", "language": "English", "sourcecountry": "US"},
    {"url": "https://finance.yahoo.com/b", "title": "Test Footwear tariffs hit margins",
     "seendate": "20261102T090000Z", "domain": "finance.yahoo.com", "language": "English", "sourcecountry": "US"},
]}
TONE = {"timeline": [{"series": "Average Tone", "data": [{"date": "20261101T000000Z", "value": -1.0},
                                                         {"date": "20261102T000000Z", "value": -2.0}]}]}


def submissions(rows=FILINGS) -> str:
    base = {"cik": CIK, "name": "Test Footwear Co", "sic": "3021", "fiscalYearEnd": "0531", "tickers": ["TSTCO"]}
    base["filings"] = {"recent": {
        "form": [r[0] for r in rows], "acceptanceDateTime": [r[1] for r in rows], "items": [r[2] for r in rows],
        "accessionNumber": [f"0001234567-{r[1][2:4]}-{n:06d}" for n, r in enumerate(rows)],
        "primaryDocument": [r[3] for r in rows], "filingDate": [r[1][:10] for r in rows],
        "reportDate": [r[4] for r in rows]}}
    return json.dumps(base)


def frames():
    rng = np.random.default_rng(1)
    n = len(SESSIONS)
    spy = 400 * np.exp(np.cumsum(rng.normal(0, 0.008, n)))
    xly = 180 * np.exp(np.cumsum(rng.normal(0, 0.009, n)))
    stock = 50 * (spy / spy[0]) * np.exp(np.cumsum(rng.normal(0, 0.006, n)))
    make = lambda c: pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c,
                                   "Volume": np.full(n, 1e6)}, index=SESSIONS)
    return {"TSTCO": make(stock), "SPY": make(spy), "XLY": make(xly)}


class Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code, self.headers = text, status, {}


@pytest.fixture
def world(monkeypatch, fixtures_dir, _isolated_home):
    home = _isolated_home
    (home / "config" / "news_names.json").write_text(json.dumps({"TSTCO": "Test Footwear"}))
    etf = json.loads((common.bundled("config", "sector_etf.json")).read_text())
    etf["overrides"]["TSTCO"] = "XLY"
    (home / "config" / "sector_etf.json").write_text(json.dumps(etf))
    monkeypatch.setattr(common, "utc_now", lambda: NOW)
    prices = frames()
    monkeypatch.setattr(common, "fetch_prices",
                        lambda t, **k: (prices[t], "2026-11-04T22:00:00Z") if t in prices
                        else (_ for _ in ()).throw(ToolError("no_data", f"no prices for {t}")))
    state = {
        "routes": {
            fund.TICKERS_URL: (fixtures_dir / "synthetic_company_tickers.json").read_text(),
            fund.SUBMISSIONS_URL.format(cik=CIK10): submissions(),
            fund.FACTS_URL.format(cik=CIK10): (fixtures_dir / "synthetic_companyfacts_tstco.json").read_text(),
            filings.DOC_URL.format(cik=int(CIK), acc="000123456726000008", doc=DOC): TENK_HTML,
        },
        "status": {}, "calls": [], "times": [],
    }

    def fake_get(url, headers=None, timeout=None):
        state["calls"].append(url)
        state["times"].append((time.monotonic(), url))
        for key, status in state["status"].items():
            if key in url:
                return Resp("error", status)
        if "mode=artlist" in url:
            return Resp(json.dumps(ARTICLES))
        if "mode=timelinetone" in url:
            return Resp(json.dumps(TONE))
        body = state["routes"].get(url)
        if body is None and url.endswith(".hdr.sgml"):   # default: the CIK in the path is the subject (A27)
            body = header_sgml(subject=url.split("/data/")[1].split("/")[0].zfill(10))
        return Resp(body) if body is not None else Resp("not found", 404)

    monkeypatch.setattr(common, "_requests_get", fake_get)
    return state


def header_sgml(subject: str, filer_cik: str = "0000777777", filer: str = "Holder Capital LP") -> str:
    """An SEC filing header in EDGAR's .hdr.sgml layout (as read live on JPM's 13G filings, 15 Dec)."""
    return (f"<SEC-HEADER>x.hdr.sgml : 20260210\n<TYPE>SC 13G/A\n<SUBJECT-COMPANY>\n<COMPANY-DATA>\n"
            f"<CONFORMED-NAME>Subject Co\n<CIK>{subject}\n</COMPANY-DATA>\n</SUBJECT-COMPANY>\n<FILED-BY>\n"
            f"<COMPANY-DATA>\n<CONFORMED-NAME>{filer}\n<CIK>{filer_cik}\n</COMPANY-DATA>\n</FILED-BY>\n</SEC-HEADER>\n")


def log_for(run):
    log = events.EventLog()
    log.start_run(run, "TSTCO", "medium", dict(calls=14, core=8, repair=5, verdict_retry=1, rounds=2, human=3),
                  adapter="scripted", model="none", as_of=common.utc_iso(NOW))
    return log


def entries(run, ids):
    return [common.read_evidence(run, i) for i in ids]


# ---------------- all connectors together ----------------

def test_every_connector_runs_in_parallel_and_reports_through_fetch_done(world, run_id):
    log = log_for(run_id)
    results = connectors.fetch_all(log, run_id, "TSTCO")
    assert {n: r.status for n, r in results.items()} == {n: "ok" for n in connectors.DEFAULT}, \
        {n: r.detail for n, r in results.items()}
    fetches = [e for e in log.events(run_id) if e["type"] == "fetch_done"]
    reported = [x["id"] for e in fetches for x in e["payload"]["entries"]]
    assert sorted(reported, key=lambda i: int(i[1:])) == sorted(
        [i for r in results.values() for i in r.ids], key=lambda i: int(i[1:]))
    for e in fetches:   # each payload is valid, strict, timed and under the size limit
        events.validate("fetch_done", "controller", e["payload"])
        assert len(events.encode(e["payload"]).encode()) <= events.MAX_PAYLOAD and e["payload"]["ms"] >= 0
    for eid in reported:   # every entry says when it became public, never after the run's as-of time
        entry = common.read_evidence(run_id, eid)
        assert entry["available_at"] <= common.utc_iso(NOW), entry


def test_a_failing_connector_does_not_stop_the_others(world, run_id):
    world["status"]["api.gdeltproject.org"] = 429
    log = log_for(run_id)
    results = connectors.fetch_all(log, run_id, "TSTCO", ["news", "deals", "tech"])
    assert results["news"].status == "failed" and results["news"].detail.startswith("rate_limited:")
    assert results["deals"].status == "ok" and results["tech"].status == "ok"
    news_events = [e["payload"] for e in log.events(run_id)
                   if e["type"] == "fetch_done" and e["payload"]["connector"] == "news"]
    assert news_events == [{"connector": "news", "status": "failed", "detail": results["news"].detail,
                            "ms": results["news"].ms, "entries": []}]


@pytest.mark.parametrize("name, break_it, status, code", [
    ("fund", lambda w: w["status"].update({"companyfacts": 503}), "failed", "source_unavailable"),
    ("deals", lambda w: w["routes"].update({fund.SUBMISSIONS_URL.format(cik=CIK10): submissions(FILINGS[:6])}),
     "no_data", "no_data"),
    ("precedent", lambda w: w["routes"].update({fund.SUBMISSIONS_URL.format(cik=CIK10): submissions(FILINGS[6:])}),
     "no_data", "no_data"),
    ("filings", lambda w: w["routes"].update({filings.DOC_URL.format(cik=int(CIK), acc="000123456726000008",
                                                                    doc=DOC): "<p>Item 1. Business</p>"}),
     "no_data", "no_data"),
    ("news", lambda w: w["status"].update({"api.gdeltproject.org": 429}), "failed", "rate_limited"),
    ("tech", lambda w: None, "ok", None),
])
def test_typed_errors_become_statuses(world, run_id, name, break_it, status, code):
    break_it(world)
    result = connectors.run_one(run_id, "TSTCO", name)
    assert result.status == status
    assert (result.detail or "").split(":")[0] == (code or "")
    if status != "ok":
        assert result.ids == []


def test_an_unexpected_exception_fails_closed_and_typed(world, run_id, monkeypatch):
    monkeypatch.setattr(deals, "classify", lambda *a: 1 / 0)
    result = connectors.run_one(run_id, "TSTCO", "deals")
    assert (result.status, result.detail, result.ids) == ("failed", "source_unavailable: internal error ZeroDivisionError", [])


def test_unknown_connector_is_bad_input(world, run_id):
    with pytest.raises(ToolError, match="unknown connector"):
        connectors.run_one(run_id, "TSTCO", "astrology")


def test_a_second_run_is_served_from_the_cache(world, run_id):
    connectors.fetch_all(log_for(run_id), run_id, "TSTCO")
    first = len(world["calls"])
    assert first > 0
    second_run = common.new_run_id()
    common.set_current_run(second_run)
    results = connectors.fetch_all(log_for(second_run), second_run, "TSTCO")
    assert all(r.status == "ok" for r in results.values())
    assert len(world["calls"]) == first   # no request at all the second time


def test_big_results_are_split_under_the_payload_limit(world, run_id):
    ids = [common.write_evidence(run_id, tool="t.py", fact=f"Fact {n} " + "x" * 300, value=n, unit="count",
                                 period="2026-11-04", source="s", url="", locator="l", source_tier="T1")["id"]
           for n in range(150)]
    parts = connectors.payloads(run_id, connectors.Result("fund", "ok", ids, None, 1.0))
    assert len(parts) > 1
    assert [x["id"] for p in parts for x in p["entries"]] == ids
    for p in parts:
        events.validate("fetch_done", "controller", p)
        assert len(events.encode(p).encode()) <= events.MAX_PAYLOAD


# ---------------- SEC pacing ----------------

def test_sec_requests_stay_under_ten_per_second_across_threads(world, monkeypatch):
    """Paced for real (no fake sleep): 30 distinct SEC requests from 6 threads."""
    monkeypatch.setattr(common, "_sleep", time.sleep)
    for n in range(30):
        world["routes"][f"https://data.sec.gov/paced/{n}.json"] = "{}"

    def worker(k):
        for n in range(k, 30, 6):
            common.http_get(f"https://data.sec.gov/paced/{n}.json", sec=True, min_interval=fund.SEC_INTERVAL)

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(6)]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stamps = sorted(t for t, url in world["times"] if "/paced/" in url)
    assert len(stamps) == 30
    worst = max(sum(1 for s in stamps if start <= s < start + 1.0) for start in stamps)
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    print(f"\nSEC pacing: 30 requests in {time.monotonic() - t0:.2f} s, worst 1-second window {worst}, "
          f"smallest gap {min(gaps) * 1000:.0f} ms")
    assert worst < 10 and min(gaps) >= fund.SEC_INTERVAL * 0.9


def test_sec_pacing_holds_when_every_sec_connector_runs_at_once(world, run_id, monkeypatch):
    monkeypatch.setattr(common, "_sleep", time.sleep)
    connectors.fetch_all(log_for(run_id), run_id, "TSTCO", ["fund", "move", "precedent", "deals", "filings"])
    stamps = sorted(t for t, url in world["times"] if "sec.gov" in url)
    assert len(stamps) >= 4
    assert max(sum(1 for s in stamps if start <= s < start + 1.0) for start in stamps) < 10


# ---------------- per connector ----------------

def test_precedent_takes_events_from_8k_item_2_02(world, run_id):
    _, ids, data = precedent.main(["TSTCO", "--from-8k", "--run", run_id])
    assert data["event_source"] == "SEC 8-K item 2.02" and data["windows"] == [5, 30, 90, 250]
    days = [e["date"] for e in data["events"]]
    assert days[:2] == ["2024-06-28", "2024-09-26"]   # 16:00 New York cutoff: after the close rolls forward
    assert len(days) == 6                              # the 1.01, 5.02 and 13D filings are not earnings
    first = common.read_evidence(run_id, data["events"][0]["id"])
    assert first["source_tier"] == "T1" and first["available_at"] == "2024-06-27T20:05:00Z"
    excess = common.read_evidence(run_id, data["events"][0]["windows"]["5"]["excess"]["id"])
    assert excess["source_tier"] == "T2"               # DECISIONS A15: weakest of T1 date and T2 prices
    assert excess["available_at"] == common.session_close_utc(excess["period"].split("/")[1])
    assert data["summary"]["250"]["n"] >= 1


def test_precedent_caller_dates_still_work_and_stay_unrated(world, run_id):
    _, _, data = precedent.main(["TSTCO", "--dates", "2025-06-27", "--etf", "XLY", "--run", run_id])
    x = common.read_evidence(run_id, data["events"][0]["windows"]["5"]["excess"]["id"])
    assert x["source_tier"] == "unrated" and data["event_source"] == "caller"
    with pytest.raises(ToolError, match="--urls goes with --dates"):
        precedent.main(["TSTCO", "--from-8k", "--urls", "https://x", "--run", run_id])


def test_deals_lists_stakes_and_deal_items_with_acceptance_times(world, run_id):
    _, ids, data = deals.main(["TSTCO", "--days", "730", "--run", run_id])
    assert [(f["kind"], f["what"]) for f in data["filings"]] == [
        ("deal", "8-K item 1.01 (material definitive agreement)"), ("stake", "Schedule 13G/A"),
        ("stake", "Schedule 13D")]
    stake = common.read_evidence(run_id, data["filings"][1]["id"])
    assert stake["source_tier"] == "T1" and stake["available_at"] == "2026-02-10T16:00:00Z"
    count = common.read_evidence(run_id, data["counts"]["stake"]["id"])
    assert count["value"] == 2 and count["derived_from"] == [f["id"] for f in data["filings"][1:]]
    _, _, recent = deals.main(["TSTCO", "--days", "60", "--run", run_id])
    assert [f["what"] for f in recent["filings"]] == ["Schedule 13D"] and recent["counts"]["deal"] is None


def test_filings_stores_item_1a_and_segments_and_checks_quotes(world, run_id):
    _, ids, data = filings.main(["TSTCO", "--run", run_id])
    risk = filings.read_part(data["cik"], data["accession"], "item_1a")
    assert risk.startswith("Item 1A. Risk Factors") and "Unresolved" not in risk and len(risk) > 2000
    assert filings.quote_in(risk, "tariffs on imported  footwear could raise our costs")
    assert not filings.quote_in(risk, "tariffs will double our margins")
    seg = filings.read_part(data["cik"], data["accession"], "segments")
    assert "North America and International" in seg and "Subsequent Events" not in seg
    entry = common.read_evidence(run_id, data["parts"]["item_1a"]["id"])
    assert entry["source_tier"] == "T1" and entry["available_at"] == "2026-07-24T20:30:00Z"
    assert data["parts"]["item_1a"]["sha256"] in entry["locator"]


def test_filings_without_a_segment_note_lists_it_unavailable(world, run_id):
    url = filings.DOC_URL.format(cik=int(CIK), acc="000123456726000008", doc=DOC)
    world["routes"][url] = TENK_HTML.split("<p>Note 12.")[0] + "</body></html>"
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    assert "segments" not in data["parts"] and data["unavailable"][0]["part"] == "segments"


def test_news_tiers_apply_only_once_approved(world, run_id, _isolated_home):
    _, _, data = news.main(["--ticker", "TSTCO", "--run", run_id])
    assert [a["tier"] for a in data["articles"]] == ["unrated", "unrated"]
    first = common.read_evidence(run_id, data["articles"][0]["id"])
    assert first["available_at"] == "2026-11-03T14:00:00Z"
    cfg = json.loads(common.bundled("config", "publisher_tiers.json").read_text())
    cfg["approved_by"] = "test owner"
    (_isolated_home / "config" / "publisher_tiers.json").write_text(json.dumps(cfg))
    _, _, data = news.main(["--ticker", "TSTCO", "--run", run_id])
    assert [a["tier"] for a in data["articles"]] == ["T3", "T4"]
    assert news.tier_for("uk.reuters.com", {"reuters.com": "T3"}) == "T3"
    assert news.tier_for("notreuters.com", {"reuters.com": "T3"}) == "unrated"


def test_fund_entries_carry_the_filing_acceptance_time(world, run_id):
    acc = json.loads((world["routes"][fund.FACTS_URL.format(cik=CIK10)]))
    accns = sorted({f["accn"] for u in acc["facts"]["us-gaap"].values() for fs in u["units"].values() for f in fs})
    rows = [("10-Q", f"2026-0{1 + n % 8}-1{n % 9}T20:00:00.000Z", "", "", "") for n in range(len(accns))]
    sub = json.loads(submissions(rows))
    sub["filings"]["recent"]["accessionNumber"] = accns
    world["routes"][fund.SUBMISSIONS_URL.format(cik=CIK10)] = json.dumps(sub)
    _, ids, _ = fund.main(["TSTCO", "--run", run_id])
    known = dict(zip(accns, (common.sec_accepted_utc(r[1]) for r in rows)))
    checked = 0
    for entry in entries(run_id, ids):
        accn = next((a for a in accns if f"accn {a}" in entry["locator"]), None)
        if accn and not entry["derived_from"]:
            assert entry["available_at"] == known[accn]
            checked += 1
    assert checked > 10


def test_tech_entries_are_available_at_the_bar_close(world, run_id):
    _, ids, _ = __import__("stockdesk.tech", fromlist=["main"]).main(["TSTCO", "--run", run_id])
    for entry in entries(run_id, ids):
        if entry["derived_from"]:   # "latest cross" is known once its inputs are: the last bar, not the cross date
            parents = entries(run_id, entry["derived_from"])
            assert entry["available_at"] == max(p["available_at"] for p in parents)
            continue
        assert entry["available_at"] == min(common.session_close_utc(entry["period"].split("/")[-1]),
                                            entry["retrieved_at"])


def test_market_time_helpers():
    assert common.session_close_utc("2026-07-01") == "2026-07-01T20:00:00Z"   # EDT
    assert common.session_close_utc("2026-12-01") == "2026-12-01T21:00:00Z"   # EST
    assert common.bar_available_at("2026-12-01", "2026-12-01T18:00:00Z") == "2026-12-01T18:00:00Z"
    assert common.sec_accepted_utc("2026-02-03T21:05:12.000Z") == "2026-02-03T21:05:12Z"
    assert common.sec_accepted_utc("") is None


# ---------------- SEC older-filings pages ----------------

def _columns(rows, first=0):
    return {"form": [r[0] for r in rows], "acceptanceDateTime": [r[1] for r in rows], "items": [r[2] for r in rows],
            "accessionNumber": [f"0001234567-{r[1][2:4]}-9{first + n:05d}" for n, r in enumerate(rows)],
            "primaryDocument": [r[3] for r in rows], "filingDate": [r[1][:10] for r in rows],
            "reportDate": [r[4] for r in rows]}


def quarterly_earnings(first_year, last_year):
    """8-K item 2.02 after the close in late Jan/Apr/Jul/Oct, every year in the range."""
    return [("8-K", f"{y}-{m:02d}-2{2 + (y % 3)}T21:05:00.000Z", "2.02;9.01", "", "")
            for y in range(first_year, last_year + 1) for m in (1, 4, 7, 10)]


@pytest.fixture
def paged(world, monkeypatch):
    """recent holds 2024 onward; page 001 holds 2016-2023 (earnings, a 13D, noise), page 002 is 2008-2015."""
    recent = quarterly_earnings(2024, 2026)[:-1] + [("SC 13G", "2026-05-01T15:00:00.000Z", "", "", "")]
    page1 = quarterly_earnings(2016, 2023) + [("SC 13D", "2019-03-04T15:00:00.000Z", "", "", ""),
                                              ("SCHEDULE 13D/A", "2023-12-01T15:00:00.000Z", "", "", "")]
    page2 = quarterly_earnings(2008, 2015)
    sub = json.loads(submissions(recent))
    sub["filings"]["files"] = [
        {"name": "CIK0001234567-submissions-002.json", "filingCount": len(page2), "filingFrom": "2008-01-22",
         "filingTo": "2015-10-24"},
        {"name": "CIK0001234567-submissions-001.json", "filingCount": len(page1), "filingFrom": "2016-01-22",
         "filingTo": "2023-12-01"},
    ]
    world["routes"][fund.SUBMISSIONS_URL.format(cik=CIK10)] = json.dumps(sub)
    world["routes"]["https://data.sec.gov/submissions/CIK0001234567-submissions-001.json"] = json.dumps(_columns(page1))
    world["routes"]["https://data.sec.gov/submissions/CIK0001234567-submissions-002.json"] = json.dumps(
        _columns(page2, 500))
    long_sessions = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-11-04", periods=2900)]
    rng = np.random.default_rng(3)
    make = lambda c: pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": np.full(len(c), 1e6)},
                                  index=long_sessions)
    long = {t: make(100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(long_sessions))))) for t in ("TSTCO", "SPY", "XLY")}
    monkeypatch.setattr(common, "fetch_prices", lambda t, **k: (long[t], "2026-11-04T22:00:00Z"))
    return world


def pages_read(world):
    return sorted({u.rsplit("/", 1)[1] for u in world["calls"] if "-submissions-" in u})


def test_precedent_reads_older_pages_to_find_40_earnings_8ks(paged, run_id):
    _, _, data = precedent.main(["TSTCO", "--from-8k", "--run", run_id])
    days = [e["date"] for e in data["events"]]
    assert len(days) == precedent.MAX_8K_EVENTS == 40
    assert days[0].startswith("2016-10") and days[-1].startswith("2026-07")   # 11 recent + newest 29 of page 001
    assert pages_read(paged) == ["CIK0001234567-submissions-001.json"]      # page 002 ends before the lookback
    first = common.read_evidence(run_id, data["events"][0]["id"])
    assert first["source_tier"] == "T1" and first["available_at"].startswith("2016-10-2")


def test_deals_finds_older_13d_filings_on_older_pages(paged, run_id):
    _, _, data = deals.main(["TSTCO", "--days", "1825", "--run", run_id])
    assert [f["what"] for f in data["filings"]] == ["Schedule 13D/A", "Schedule 13G"]   # 2019 13D is too old
    _, _, recent_only = deals.main(["TSTCO", "--days", "365", "--run", run_id])
    assert [f["what"] for f in recent_only["filings"]] == ["Schedule 13G"]


def test_a_short_window_never_reads_older_pages(paged, run_id):
    _, _, data = deals.main(["TSTCO", "--days", "365", "--run", run_id])
    assert pages_read(paged) == [] and data["filings"]


def test_an_unreadable_older_page_fails_closed(paged, run_id):
    paged["status"]["submissions-001"] = 503
    with pytest.raises(ToolError) as caught:
        deals.main(["TSTCO", "--days", "1825", "--run", run_id])
    assert caught.value.code == "source_unavailable"


def test_an_odd_older_page_name_is_refused_before_any_request(paged, run_id):
    sub = json.loads(paged["routes"][fund.SUBMISSIONS_URL.format(cik=CIK10)])
    sub["filings"]["files"][1]["name"] = "../../evil.json"
    paged["routes"][fund.SUBMISSIONS_URL.format(cik=CIK10)] = json.dumps(sub)
    with pytest.raises(ToolError, match="unexpected older-filings entry"):
        deals.main(["TSTCO", "--days", "1825", "--run", run_id])
    assert not any("evil" in u for u in paged["calls"])


# ---------------- breaks found by the live NKE run (15 Dec): synthetic copies of the layouts, no fetched text ----

FILLER = " ".join(["Changes in input costs and freight rates could lower the margins of our products."] * 50)
MDNA = " ".join(["Revenues by region moved with currency and wholesale demand during the fiscal year."] * 60)
NOTE = " ".join(["The chief operating decision maker reviews revenue and earnings before interest by region."] * 30)
FOOTER = "<p>2026 FORM 10-K 23</p><p>Table of Contents</p>"
NKE_SHAPED = f"""<html><body>
<table><tr><td>ITEM 1A.</td><td>Risk Factors</td><td>8</td></tr>
<tr><td>ITEM 1B.</td><td>Unresolved Staff Comments</td><td>24</td></tr><tr><td>ITEM 8.</td><td>Financial Statements</td></tr></table>
<p>ITEM 1. BUSINESS</p><p>We design and sell athletic footwear. See</p>
<p>Item 1A. Risk Factors, for additional discussion of how sourcing could affect our business.</p><p>{FILLER}</p>
<p>ITEM 1A. RISK FACTORS</p><p>Special Note Regarding Forward-Looking Statements</p><p>{RISK}</p>{FOOTER}
<p>Our shares could fall if we miss expectations, as described in Item 2. Properties of other filings.</p>
<p>{RISK}</p>{FOOTER}
<p>ITEM 1B. UNRESOLVED STAFF COMMENTS</p><p>None.</p>
<p>ITEM 7. MANAGEMENT'S DISCUSSION AND ANALYSIS</p>
<p>SEGMENT INFORMATION</p><p>See Note 15 — Segment Information in the accompanying Notes for a description of our
segments.</p><p>{MDNA}</p>
<p>ITEM 8. FINANCIAL STATEMENTS AND SUPPLEMENTARY DATA</p>
<p>NOTES TO CONSOLIDATED FINANCIAL STATEMENTS</p><p>Note 15</p><p>Segment Information</p><p>Note 16</p><p>Leases</p>
<p>NOTE 15 — SEGMENT INFORMATION</p><p>{NOTE}</p><p>{SEGMENT}</p><p>7,540</p><p>2026 FORM 10-K 87</p><p>Table of Contents</p>
<p>NOTE 16 — COMMITMENTS AND CONTINGENCIES</p><p>None material.</p></body></html>"""


def tenk(world, html):
    world["routes"][filings.DOC_URL.format(cik=int(CIK), acc="000123456726000008", doc=DOC)] = html


def test_item_1a_skips_a_cross_reference_and_starts_at_the_heading(world, run_id):
    tenk(world, NKE_SHAPED)
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    risk = filings.read_part(data["cik"], data["accession"], "item_1a")
    assert risk.startswith("ITEM 1A. RISK FACTORS\n")
    assert "for additional discussion" not in risk and "input costs and freight" not in risk   # Item 1 left out
    assert "as described in Item 2. Properties" in risk          # a mention inside Item 1A does not end it
    assert "UNRESOLVED" not in risk
    assert not risk.rstrip().endswith(("Table of Contents", "FORM 10-K 23"))   # page furniture trimmed at the end


def test_item_1a_with_only_cross_references_is_no_data(world, run_id):
    tenk(world, NKE_SHAPED.replace("<p>ITEM 1A. RISK FACTORS</p>", "<p>Risks</p>"))
    with pytest.raises(ToolError) as caught:
        filings.main(["TSTCO", "--run", run_id])
    assert caught.value.code == "no_data"


def test_segments_is_the_note_not_the_mdna_pointer(world, run_id):
    tenk(world, NKE_SHAPED)
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    seg = filings.read_part(data["cik"], data["accession"], "segments")
    assert seg.startswith("NOTE 15 — SEGMENT INFORMATION\n")
    assert "chief operating decision maker" in seg and "7,540" in seg
    assert "See Note 15" not in seg and "currency and wholesale" not in seg and "COMMITMENTS" not in seg
    assert not seg.rstrip().endswith("Table of Contents")


def test_segments_after_item_8_without_a_note_label_still_counts(world, run_id):
    tenk(world, NKE_SHAPED.replace("<p>NOTE 15 — SEGMENT INFORMATION</p>", "<p>Segment Reporting</p>"))
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    seg = filings.read_part(data["cik"], data["accession"], "segments")
    assert seg.startswith("Segment Reporting\n") and "chief operating decision maker" in seg


def test_a_segment_heading_only_in_mdna_is_unavailable(world, run_id):
    tenk(world, NKE_SHAPED.split("<p>ITEM 8.")[0] + "</body></html>")
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    assert "segments" not in data["parts"] and data["unavailable"][0]["part"] == "segments"


def with_repeats(rows, days=5):
    """NKE's layout: a second 8-K with item 2.02 a few days after each earnings release."""
    out = []
    for r in rows:
        out.append(r)
        if "2.02" in r[2]:
            stamp = datetime.strptime(r[1][:10], "%Y-%m-%d") + pd.Timedelta(days=days)
            out.append((r[0], stamp.strftime("%Y-%m-%d") + "T20:30:00.000Z", "2.02;9.01", "", ""))
    return out


def test_a_repeat_2_02_within_10_sessions_is_the_same_event(world, run_id):
    rows = with_repeats(FILINGS) + [("8-K", "2025-10-20T20:30:00.000Z", "2.02", "", "")]   # 14 sessions later
    world["routes"][fund.SUBMISSIONS_URL.format(cik=CIK10)] = submissions(rows)
    _, _, data = precedent.main(["TSTCO", "--from-8k", "--run", run_id])
    days = [e["date"] for e in data["events"]]
    assert len(days) == 7 and days[:2] == ["2024-06-28", "2024-09-26"]   # earliest filing kept; 6 merged + 1 alone
    assert days[-1] == "2025-10-21"                                        # beyond 10 sessions: its own event
    first = data["events"][0]
    assert len(first["filings"]) == 2 and len(data["events"][-1]["filings"]) == 1
    entry = common.read_evidence(run_id, first["id"])
    assert entry["available_at"] == "2024-06-27T20:05:00Z"                # the earliest filing's acceptance
    assert first["filings"][1] in entry["locator"] and "same event (A24" in entry["locator"]
    assert data["summary"]["5"]["n"] == 7


def test_merging_follows_trading_sessions_not_calendar_days(world, run_id):
    filing = lambda stamp: {"accepted": stamp, "accession": stamp, "url": "u", "codes": ["2.02"]}
    sessions = SESSIONS[-40:]
    tenth, eleventh = sessions[10], sessions[11]
    early = precedent.earnings_events([filing("2001-01-02T14:00:00.000Z")], sessions)
    assert early[0] == [] and "no trading session within 7 days" in early[2][0]   # before the price history
    pairs, by_session, _ = precedent.earnings_events(
        [filing(sessions[0] + "T14:00:00.000Z"), filing(tenth + "T14:00:00.000Z"),
         filing(sessions[25] + "T14:00:00.000Z"), filing(sessions[25 + 11] + "T14:00:00.000Z")], sessions)
    assert [p[0] for p in pairs] == [sessions[0], sessions[25], sessions[36]]
    assert [m["session"] for m in by_session[sessions[0]]["merged"]] == [tenth]
    assert eleventh not in by_session


def test_repeats_do_not_shrink_precedent_below_40_distinct_events(paged, run_id):
    sub = json.loads(paged["routes"][fund.SUBMISSIONS_URL.format(cik=CIK10)])
    recent = with_repeats(quarterly_earnings(2024, 2026)[:-1])
    sub["filings"]["recent"] = json.loads(submissions(recent))["filings"]["recent"]
    paged["routes"][fund.SUBMISSIONS_URL.format(cik=CIK10)] = json.dumps(sub)
    page1 = "https://data.sec.gov/submissions/CIK0001234567-submissions-001.json"
    paged["routes"][page1] = json.dumps(_columns(with_repeats(quarterly_earnings(2016, 2023))))
    _, _, data = precedent.main(["TSTCO", "--from-8k", "--run", run_id])
    days = [e["date"] for e in data["events"]]
    assert len(days) == 40 and days[0].startswith("2016-10") and days[-1].startswith("2026-07")
    assert all(len(e["filings"]) == 2 for e in data["events"])


def test_precedent_reads_further_back_when_eleven_years_hold_fewer_than_40(paged, run_id, monkeypatch):
    page1 = "https://data.sec.gov/submissions/CIK0001234567-submissions-001.json"
    sparse = [r for r in quarterly_earnings(2016, 2023) if r[1][:4] not in ("2018", "2019")]   # 8 quarters missing
    paged["routes"][page1] = json.dumps(_columns(sparse))
    longer = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-11-04", periods=4300)]   # back to 2010
    rng = np.random.default_rng(5)
    make = lambda c: pd.DataFrame({"Close": c}, index=longer)
    prices = {t: make(100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(longer))))) for t in ("TSTCO", "SPY", "XLY")}
    monkeypatch.setattr(common, "fetch_prices", lambda t, **k: (prices[t], "2026-11-04T22:00:00Z"))
    _, _, data = precedent.main(["TSTCO", "--from-8k", "--run", run_id])
    days = [e["date"] for e in data["events"]]
    assert len(days) == 40 and days[0] < "2016-01-01"                     # reached into page 002 (2008-2015)
    assert pages_read(paged) == ["CIK0001234567-submissions-001.json", "CIK0001234567-submissions-002.json"]


# ---------------- breaks found by the live AAPL / JPM / XOM run (15 Dec): synthetic copies of the layouts ----------

AUDIT = " ".join(["We have audited the consolidated balance sheets of the Company and the related statements."] * 30)
AAPL_SHAPED = f"""<html><body>
<p>Item 1A. Risk Factors</p><p>{RISK}</p><p>Item 1B. Unresolved Staff Comments</p><p>None.</p>
<p>Item 8. Financial Statements and Supplementary Data</p><p>{MDNA}</p>
<p>Note 13 – Commitments</p><p>{FILLER}</p>
<p>Note 14 – Segment Information and Geographic Data</p><p>{NOTE}</p><p>{SEGMENT}</p>
<p>Apple-like Co. | 2026 Form 10-K | 53</p>
<p>Report of Independent Registered Public Accounting Firm</p><p>{AUDIT}</p><p>/s/ Auditor LLP</p>
<p>Report of Independent Registered Public Accounting Firm</p><p>{AUDIT}</p><p>/s/ Auditor LLP</p>
<p>Item 9. Changes in and Disagreements with Accountants</p><p>None.</p>
<p>Item 9A. Controls and Procedures</p></body></html>"""

JPM_RISK_END = "<p>31</p><p>Parts I and II</p>"
JPM_SHAPED = f"""<html><body>
<p>Part I</p><p>Item 1A. Risk Factors.</p><p>{RISK}</p><p>30</p><p>Part I</p><p>{RISK}</p>{JPM_RISK_END}
<p>Item 1B. Unresolved Staff Comments.</p><p>None.</p>
<p>Item 8. Financial Statements and Supplementary Data.</p><p>Refer to the Financial Statements on page 170.</p>
<p>Item 9A. Controls and Procedures.</p><p>None.</p>
<p>Notes to consolidated financial statements</p><p>Note 32 – Business segments &amp; Corporate</p><p>Note 33 – Parent Company</p>
<p>BUSINESS SEGMENT &amp; CORPORATE RESULTS</p><p>{MDNA}</p>
<p>Note 31 – Litigation</p><p>{FILLER}</p>
<p>Note 32 – Business segments &amp; Corporate</p><p>{NOTE}</p><p>{SEGMENT}</p>
<p>JPM-like Co./2025 Form 10-K</p><p>309</p><p>Notes to consolidated financial statements</p>
<p>Note 33 – Parent Company</p><p>The following tables present Parent Company-only financial statements.</p>
</body></html>"""


def test_the_last_note_stops_at_the_auditors_report(world, run_id):
    tenk(world, AAPL_SHAPED)
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    seg = filings.read_part(data["cik"], data["accession"], "segments")
    assert seg.startswith("Note 14 – Segment Information and Geographic Data\n")
    assert "two segments" in seg
    assert "Report of Independent" not in seg and "/s/" not in seg and "We have audited" not in seg
    assert not seg.rstrip().endswith("Form 10-K | 53")


def test_the_last_note_stops_at_managements_internal_control_report(world, run_id):
    tenk(world, AAPL_SHAPED.replace("Report of Independent Registered Public Accounting Firm",
                                    "Management’s Report on Internal Control over Financial Reporting", 1))
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    seg = filings.read_part(data["cik"], data["accession"], "segments")
    assert "two segments" in seg and "Management’s Report" not in seg and "We have audited" not in seg


def test_a_business_segments_note_is_found(world, run_id):
    tenk(world, JPM_SHAPED)
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    seg = filings.read_part(data["cik"], data["accession"], "segments")
    assert seg.startswith("Note 32 – Business segments & Corporate\n")
    assert "chief operating decision maker" in seg and "two segments" in seg
    assert "Parent Company" not in seg and "currency and wholesale" not in seg   # not Note 33, not MD&A
    assert seg.rstrip().endswith("by region.")                    # footer and running header trimmed


def test_an_unlabelled_business_segment_heading_before_the_notes_is_not_the_note(world, run_id):
    tenk(world, JPM_SHAPED.replace("<p>Note 32 – Business segments &amp; Corporate</p><p>{N}</p>".format(N=NOTE),
                                   f"<p>{NOTE}</p>"))
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    assert "segments" not in data["parts"] and data["unavailable"][0]["part"] == "segments"


def test_item_1a_trims_a_part_running_header_at_the_end(world, run_id):
    tenk(world, JPM_SHAPED)
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    risk = filings.read_part(data["cik"], data["accession"], "item_1a")
    assert risk.startswith("Item 1A. Risk Factors.")
    assert risk.rstrip().endswith("reduce our margins.")       # "31" and "Parts I and II" trimmed
    assert "\nPart I\n" in risk                                  # running headers inside the section stay as filed


# ---------------- DECISIONS A26: successor issuers follow sourced links to the predecessor CIK -----------------------

PRED10, PRED = "0000999999", "999999"
SUCCESSOR_ROWS = [("8-K12B", "2026-09-01T12:00:00.000Z", "1.01;2.01;9.01", "", ""),
                  ("8-K", "2026-10-15T20:30:00.000Z", "2.02;9.01", "", "")]
LINK = {"ticker": "TSTCO", "successor": CIK10, "predecessor": PRED10, "effective": "2026-09-01", "form": "8-K12B",
        "accession": "0001234567-26-000000", "url": "https://www.sec.gov/Archives/edgar/data/1234567/x/d8k12b.htm",
        "quote": "Test Footwear Co, the predecessor registrant, completed its reorganization"}


def successor(world, home, link=LINK):
    """TSTCO's CIK now starts with an 8-K12B on 2026-09-01; its older filings (FILINGS) are under PRED."""
    world["routes"][fund.SUBMISSIONS_URL.format(cik=CIK10)] = submissions(SUCCESSOR_ROWS)
    world["routes"][fund.SUBMISSIONS_URL.format(cik=PRED10)] = submissions(FILINGS)
    world["routes"][filings.DOC_URL.format(cik=int(PRED), acc="000123456726000008", doc=DOC)] = TENK_HTML
    (home / "config" / "cik_predecessors.json").write_text(json.dumps({"links": [link] if link else []}))


def test_precedent_follows_history_into_the_predecessor_cik(world, run_id, _isolated_home):
    successor(world, _isolated_home)
    _, _, data = precedent.main(["TSTCO", "--from-8k", "--run", run_id])
    urls = [e["url"] for e in data["events"]]
    assert len(urls) == 7
    assert all(f"/data/{PRED}/" in u for u in urls[:6]) and f"/data/{CIK}/" in urls[-1]
    first = common.read_evidence(run_id, data["events"][0]["id"])
    assert f"predecessor CIK {PRED10}" in first["locator"] and LINK["accession"] in first["locator"]


def test_filings_reads_the_predecessors_10k_under_its_own_cik(world, run_id, _isolated_home):
    successor(world, _isolated_home)
    _, ids, data = filings.main(["TSTCO", "--run", run_id])
    assert f"/data/{PRED}/" in data["url"] and data["cik"] == PRED10
    assert filings.read_part(PRED10, data["accession"], "item_1a").startswith("Item 1A. Risk Factors")
    assert "predecessor CIK" in common.read_evidence(run_id, ids[0])["locator"]


def test_predecessor_filings_after_the_effective_date_are_left_out(world, run_id, _isolated_home):
    successor(world, _isolated_home)
    from stockdesk import move
    _cik, rows, _u, _f = move._filings("TSTCO", since="2024-01-01")
    pred = [r for r in rows if r["cik"] == PRED10]
    assert pred and max(r["accepted"][:10] for r in pred) < "2026-09-01"           # the 2026-10-01 13D is dropped
    assert {r["via"] for r in pred} == {LINK["accession"]}
    assert all(r["cik"] == CIK10 for r in rows if "via" not in r)


@pytest.mark.parametrize("tool", ["precedent", "filings", "deals"])
def test_no_link_is_history_under_predecessor_not_a_short_sample(world, run_id, _isolated_home, tool):
    successor(world, _isolated_home, link=None)
    argv = {"precedent": ["TSTCO", "--from-8k"], "filings": ["TSTCO"], "deals": ["TSTCO", "--days", "1825"]}[tool]
    module = {"precedent": precedent, "filings": filings, "deals": deals}[tool]
    with pytest.raises(ToolError) as caught:
        module.main(argv + ["--run", run_id])
    assert caught.value.code == "no_data" and "history under predecessor issuer" in caught.value.detail


def test_a_window_inside_the_successors_record_needs_no_link(world, run_id, _isolated_home):
    successor(world, _isolated_home, link=None)
    from stockdesk import move
    _cik, rows, _u, _f = move._filings("TSTCO", since="2026-09-15")
    assert {r["cik"] for r in rows} == {CIK10}


@pytest.mark.parametrize("drop", ["quote", "accession", "url", "predecessor", "effective"])
def test_a_link_without_its_source_is_refused(world, run_id, _isolated_home, drop):
    successor(world, _isolated_home, link={k: v for k, v in LINK.items() if k != drop})
    with pytest.raises(ToolError) as caught:
        filings.main(["TSTCO", "--run", run_id])
    assert caught.value.code == "bad_input"


def test_fund_merges_predecessor_facts_filed_before_the_link(world, run_id, _isolated_home, fixtures_dir):
    successor(world, _isolated_home, link=dict(LINK, effective="2026-10-01"))
    world["routes"][fund.FACTS_URL.format(cik=CIK10)] = json.dumps({"facts": {"us-gaap": {}}})
    world["routes"][fund.FACTS_URL.format(cik=PRED10)] = (fixtures_dir / "synthetic_companyfacts_tstco.json").read_text()
    _, ids, data = fund.main(["TSTCO", "--quarters", "4", "--run", run_id])
    entries = [common.read_evidence(run_id, i) for i in ids]
    sec_facts = [e for e in entries if e["source"].startswith("SEC EDGAR companyfacts,")]
    assert sec_facts and all(e["url"] == fund.FACTS_URL.format(cik=PRED10) for e in sec_facts)
    late = {i["accn"] for t in json.loads((fixtures_dir / "synthetic_companyfacts_tstco.json").read_text())
            ["facts"]["us-gaap"].values() for u in t["units"].values() for i in u if i["filed"] >= "2026-10-01"}
    assert late and not any(a in e["locator"] for e in sec_facts for a in late)   # nothing filed after the link


def test_fund_without_a_link_says_history_under_predecessor(world, run_id, _isolated_home):
    successor(world, _isolated_home, link=None)
    try:
        _, _, data = fund.main(["TSTCO", "--quarters", "4", "--run", run_id])
    except ToolError:
        pytest.fail("fund keeps what the successor filed; the gap is reported, not raised")
    assert any(u["metric"] == "history" and "history under predecessor issuer" in u["reason"]
               for u in data["unavailable"])


# ---------------- DECISIONS A27: a stake counts only when the company is the filing's subject -----------------------

def hdr_url(n):   # the n-th FILINGS row's header URL (accessions follow submissions())
    return deals.HEADER_URL.format(cik=int(CIK), acc=f"00012345672600{n:04d}", accession=f"0001234567-26-{n:06d}")


def test_a_13g_the_company_filed_about_another_company_is_left_out(world, run_id):
    world["routes"][hdr_url(7)] = header_sgml(subject="0000849869", filer_cik=CIK10, filer="Test Footwear Co")
    _, _, data = deals.main(["TSTCO", "--days", "1825", "--run", run_id])
    assert [f["what"] for f in data["filings"] if f["kind"] == "stake"] == ["Schedule 13D"]
    assert data["not_subject"] == ["0001234567-26-000007"] and data["counts"]["stake"]["value"] == 1


def test_a_stake_names_its_filer_from_the_header(world, run_id):
    world["routes"][hdr_url(10)] = header_sgml(subject=CIK10, filer="Activist Partners LP")
    _, _, data = deals.main(["TSTCO", "--days", "1825", "--run", run_id])
    stake = [f for f in data["filings"] if f["what"] == "Schedule 13D"][0]
    assert stake["filed_by"] == ["Activist Partners LP"]
    entry = common.read_evidence(run_id, stake["id"])
    assert "by Activist Partners LP" in entry["fact"] and "subject company per the SEC header" in entry["locator"]
    assert [f["filed_by"] for f in data["filings"] if f["kind"] == "deal"] == [[]]   # 8-K deals need no header


@pytest.mark.parametrize("body", [None, "<SEC-HEADER>no subject block</SEC-HEADER>"])
def test_an_unreadable_header_fails_the_call_not_the_count(world, run_id, body):
    if body is None:
        world["status"][hdr_url(7).rsplit("/", 1)[1]] = 404
    else:
        world["routes"][hdr_url(7)] = body
    with pytest.raises(ToolError) as caught:
        deals.main(["TSTCO", "--days", "1825", "--run", run_id])
    assert caught.value.code == "source_unavailable" and "0001234567-26-000007" in caught.value.detail


def test_headers_are_read_once_then_from_the_cache(world, run_id):
    deals.main(["TSTCO", "--days", "1825", "--run", run_id])
    deals.main(["TSTCO", "--days", "1825", "--run", run_id])
    assert sum(u.endswith(".hdr.sgml") for u in world["calls"]) == 2   # two stake filings, each header fetched once


def test_a_segments_and_related_information_note_is_found(world, run_id):
    """XOM's 2025 10-K (read live 15 Dec): "Note 3. Disclosures about Segments and Related Information"."""
    html = NKE_SHAPED.replace("NOTE 15 — SEGMENT INFORMATION", "Note 3. Disclosures about Segments and Related Information")
    html = html.replace("<p>Table of Contents</p>\n<p>NOTE 16", "<p>Table of Contents</p><p>Financial Table of Contents</p>\n<p>NOTE 16")
    assert "Financial Table of Contents" in html
    tenk(world, html)
    _, _, data = filings.main(["TSTCO", "--run", run_id])
    seg = filings.read_part(data["cik"], data["accession"], "segments")
    assert seg.startswith("Note 3. Disclosures about Segments and Related Information\n")
    assert "chief operating decision maker" in seg and "COMMITMENTS" not in seg
    assert seg.rstrip().endswith("7,540")                       # "84 / Table of Contents / Financial Table..." trimmed


def test_sec_hosts_share_one_pacing_key(world, run_id, monkeypatch):
    """SEC's 10-per-second limit covers data.sec.gov and www.sec.gov together, so requests to both are spaced as one."""
    monkeypatch.setattr(common, "_sleep", time.sleep)
    for n in range(4):
        world["routes"][f"https://data.sec.gov/x{n}"] = world["routes"][f"https://www.sec.gov/y{n}"] = "{}"
    for n in range(4):
        common.http_get(f"https://data.sec.gov/x{n}", sec=True, min_interval=fund.SEC_INTERVAL, ttl=0)
        common.http_get(f"https://www.sec.gov/y{n}", sec=True, min_interval=fund.SEC_INTERVAL, ttl=0)
    stamps = sorted(t for t, url in world["times"] if "sec.gov" in url)
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert len(stamps) == 8 and min(gaps) >= fund.SEC_INTERVAL * 0.9
