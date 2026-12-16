"""scripts/gdelt_reliability.py, offline: the request, the classes, the trial loop and the report's numbers."""
from __future__ import annotations

import json
import sys
from datetime import timezone
from pathlib import Path

import pytest
import requests

from stockdesk import common, news
from stockdesk.engine import connectors

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import gdelt_reliability as gr  # noqa: E402

RATE_TEXT = "Please limit requests to one every 5 seconds."
START = 1_800_000_000.0  # 2027-01-15T08:00:00Z


class Resp:
    def __init__(self, text="", status=200, headers=None):
        self.text, self.status_code, self.headers = text, status, headers or {}


def artlist(*titles):
    return json.dumps({"articles": [
        {"url": f"https://example.com/story-{i}", "title": t, "seendate": f"2026121{i}T120000Z",
         "domain": "example.com", "language": "English", "sourcecountry": "United States"}
        for i, t in enumerate(titles)]})


class FakeClock:
    """Wall time, uptime and perf move together, except across a sleep of the Mac (wall time only)."""

    def __init__(self):
        self.t, self.up, self.p, self.naps, self.mac_sleeps = START, 1000.0, 0.0, 0, {}

    def clock(self):
        return gr.Clock(wall=lambda: self.t, uptime=lambda: self.up, perf=lambda: self.p, sleep=self.sleep)

    def advance(self, seconds):
        self.t += seconds
        self.up += seconds
        self.p += seconds

    def sleep(self, seconds):
        self.naps += 1
        self.advance(seconds)
        self.t += self.mac_sleeps.pop(self.naps, 0.0)


def scripted(fake, outcomes):
    """A requests.get stand-in: each call takes `latency` seconds, then answers or raises."""
    calls = []

    def get(url, headers=None, timeout=None):
        latency, answer = outcomes[len(calls)]
        calls.append((url, headers, timeout))
        fake.advance(latency)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    return get, calls


def test_a_trial_sends_the_runs_first_news_request(run_id, monkeypatch):
    seen = []

    def fake_get(url, headers=None, timeout=None):
        seen.append((url, headers, timeout))
        return Resp(json.dumps({"articles": []}))

    monkeypatch.setattr(common, "_requests_get", fake_get)
    with pytest.raises(common.ToolError):  # no articles is no_data, after the artlist request went out
        news.main(connectors.CONNECTORS["news"].args("AAPL") + ["--run", run_id])
    req = gr.run_request("AAPL")
    assert "mode=artlist" in seen[0][0] and req.url == seen[0][0] and req.days == 90 and req.name == "Apple"
    sent = []
    gr.send(req, timeout=gr.TIMEOUT_S, get=lambda url, headers=None, timeout=None: sent.append(
        (url, headers, timeout)) or Resp(""))
    assert sent == [seen[0]]  # the same URL, headers and timeout as the connector
    assert sent[0][1]["User-Agent"] == common.GENERIC_UA and "@" not in sent[0][1]["User-Agent"]


def test_a_ticker_with_no_news_name_is_refused_before_any_request():
    with pytest.raises(common.ToolError) as caught:
        gr.run_request("JPM")
    assert caught.value.code == "bad_input"


@pytest.mark.parametrize("status, text, error, expected", [
    (200, artlist("Apple shares rise after earnings", "Markets close higher"), None, "ok_useful"),
    (200, artlist("APPLE guidance in focus"), None, "ok_useful"),
    (200, artlist("Apple's services revenue grows"), None, "ok_useful"),
    (200, artlist("Pineapple growers report earnings", "Snapple shares"), None, "ok_noise"),
    (200, json.dumps({"articles": []}), None, "ok_noise"),
    (200, "", None, "ok_noise"),
    (200, "{}", None, "ok_noise"),
    (429, RATE_TEXT, None, "refused"),
    (403, "Forbidden", None, "refused"),
    (200, RATE_TEXT, None, "refused"),
    (None, "", requests.ReadTimeout("read timed out"), "timeout"),
    (None, "", requests.ConnectTimeout("connect timed out"), "timeout"),
    (None, "", requests.ConnectionError("connection reset"), "network"),
    (None, "", requests.exceptions.SSLError("bad handshake"), "network"),
    (503, "Service Unavailable", None, "network"),
    (500, "", None, "network"),
    (404, "not found", None, "network"),
    (200, "<html>Bad gateway</html>", None, "network"),
    (200, json.dumps({"articles": "oops"}), None, "network"),
])
def test_each_answer_gets_one_class(status, text, error, expected):
    assert gr.classify(status, text, error, "Apple")["class"] == expected


def test_useful_counts_only_headlines_that_name_the_company():
    result = gr.classify(200, artlist("Apple earnings beat", "Pineapple prices", "Tech shares slip"), None, "Apple")
    assert (result["class"], result["articles"], result["useful"]) == ("ok_useful", 3, 1)
    assert result["titles"] == ["Apple earnings beat", "Pineapple prices", "Tech shares slip"]
    assert result["newest_seen"] == "20261212T120000Z"


def test_a_trial_never_reads_or_writes_the_response_cache():
    req = gr.run_request("AAPL")
    common.cache_put(f"GET {req.url}", artlist("Apple cached headline"))
    before = {p: p.read_bytes() for p in common.cache_root().rglob("*.json")}
    get_calls = []
    result = gr.send(req, timeout=30.0, get=lambda url, headers=None, timeout=None: get_calls.append(url) or Resp(
        RATE_TEXT, 429, {"Retry-After": "60"}))
    assert get_calls == [req.url] and result["class"] == "refused" and result["retry_after"] == "60"
    assert {p: p.read_bytes() for p in common.cache_root().rglob("*.json")} == before


def test_an_unexpected_exception_is_a_failed_trial_not_a_crash():
    def broken(url, headers=None, timeout=None):
        raise ValueError("odd")

    result = gr.send(gr.run_request("AAPL"), timeout=30.0, get=broken)
    assert (result["class"], result["detail"], result["status"]) == ("network", "ValueError", None)


def test_latency_is_the_request_alone():
    fake = FakeClock()
    get, _ = scripted(fake, [(1.25, Resp(artlist("Apple shares")))])
    result = gr.send(gr.run_request("AAPL"), timeout=30.0, get=get, perf=lambda: fake.p)
    assert result["latency_s"] == 1.25 and result["status"] == 200 and result["bytes"] > 0


def test_trials_run_one_interval_apart_and_each_is_logged(tmp_path):
    fake = FakeClock()
    get, calls = scripted(fake, [
        (0.8, Resp(artlist("Apple shares rise"))),
        (12.0, Resp(RATE_TEXT, 429)),
        (30.0, requests.ReadTimeout("read timed out")),
        (0.5, Resp(artlist("Pineapple prices"))),
    ])
    lines = []
    trials = gr.run_trials(tmp_path, gr.run_request("AAPL"), trials=4, interval=900.0, clock=fake.clock(), get=get,
                           pace=False, header_extra={"git": "abc123"}, say=lines.append)
    header, logged = gr.read_log(tmp_path / gr.LOG_FILE)
    assert header["git"] == "abc123" and header["cache"] == "off" and header["retries"] == 0
    assert logged == trials and [t["n"] for t in logged] == [1, 2, 3, 4]
    assert [t["class"] for t in logged] == ["ok_useful", "refused", "timeout", "ok_noise"]
    assert [t["latency_s"] for t in logged] == [0.8, 12.0, 30.0, 0.5]
    starts = [gr.epoch_of(t["started_at"]) for t in logged]
    assert starts == [START, START + 900, START + 1800, START + 2700]  # from start to start, not end to start
    assert [t["gap_s"] for t in logged] == [None, 900.0, 900.0, 900.0]
    assert not any(t["after_sleep"] for t in logged) and len(calls) == 4 and len(lines) == 4
    assert not list(common.cache_root().rglob("*.json"))  # nothing cached


def test_a_trial_due_while_the_mac_slept_runs_on_wake_and_is_marked(tmp_path):
    fake = FakeClock()
    fake.mac_sleeps = {2: 7200.0}  # during the second nap before trial 2, the Mac sleeps two hours
    get, _ = scripted(fake, [(1.0, Resp(artlist("Apple"))), (1.0, Resp(artlist("Apple"))),
                             (1.0, Resp(artlist("Apple")))])
    logged = gr.run_trials(tmp_path, gr.run_request("AAPL"), trials=3, interval=900.0, clock=fake.clock(), get=get,
                           pace=False, say=lambda line: None)
    second, third = logged[1], logged[2]
    assert second["after_sleep"] and second["slept_s"] == 7200.0 and second["late_s"] > gr.SLEEP_GAP_S
    assert gr.epoch_of(third["started_at"]) - gr.epoch_of(second["started_at"]) == 900.0
    assert not third["after_sleep"]


class Died(BaseException):
    pass


def test_a_job_that_died_resumes_where_it_stopped(tmp_path):
    fake = FakeClock()
    req = gr.run_request("AAPL")
    get, _ = scripted(fake, [(1.0, Resp(artlist("Apple")))] * 5)
    naps = {"left": 3}

    def dying_sleep(seconds):
        naps["left"] -= 1
        if naps["left"] < 0:
            raise Died()
        fake.sleep(seconds)

    clock = fake.clock()
    clock.sleep = dying_sleep
    with pytest.raises(Died):
        gr.run_trials(tmp_path, req, trials=5, interval=60.0, clock=clock, get=get, pace=False, say=lambda line: None)
    _, first_part = gr.read_log(tmp_path / gr.LOG_FILE)
    assert 1 <= len(first_part) < 5
    fake.advance(3600)  # an hour later the job is started again
    said = []
    logged = gr.run_trials(tmp_path, req, trials=5, interval=60.0, clock=fake.clock(), get=get, pace=False,
                           say=said.append)
    assert [t["n"] for t in logged] == [1, 2, 3, 4, 5] and said[0].startswith("resuming after trial")
    text = (tmp_path / gr.LOG_FILE).read_text(encoding="utf-8")
    assert text.count('"kind": "header"') == 1
    assert logged[len(first_part)]["gap_s"] > 3600  # the long gap is visible in the log
    with pytest.raises(SystemExit, match="other settings"):
        gr.run_trials(tmp_path, req, trials=5, interval=120.0, clock=fake.clock(), get=get, pace=False)


@pytest.mark.parametrize("k, n, low, high", [
    (0, 10, 0.0, 0.2775), (1, 10, 0.0179, 0.4042), (5, 10, 0.2366, 0.7634), (10, 10, 0.7225, 1.0),
])
def test_wilson_interval_matches_published_values(k, n, low, high):
    lo, hi = gr.wilson(k, n)
    assert lo == pytest.approx(low, abs=1e-4) and hi == pytest.approx(high, abs=1e-4)


def test_wilson_with_no_trials_is_none():
    assert gr.wilson(0, 0) is None


def test_percentile_is_nearest_rank():
    assert gr.percentile([], 50) is None
    assert gr.percentile([7.0], 95) == 7.0
    assert gr.percentile([4, 1, 3, 2], 50) == 2
    assert gr.percentile(list(range(1, 21)), 95) == 19
    assert gr.percentile(list(range(1, 101)), 95) == 95


def trial(n, cls, latency, hour, minute=5):
    started = START - 8 * 3600 + hour * 3600 + minute * 60  # START is 08:00 UTC, so this is hour:minute UTC
    return {"kind": "trial", "n": n, "class": cls, "latency_s": latency, "started_at": gr.iso(started, ms=True),
            "late_s": 0.0, "gap_s": None if n == 1 else 900.0, "after_sleep": False}


def test_summary_counts_rates_latency_and_hours():
    trials = [
        trial(1, "ok_useful", 1.0, 0), trial(2, "refused", 12.0, 0, 20), trial(3, "refused", 13.0, 0, 35),
        trial(4, "ok_noise", 2.0, 0, 50), trial(5, "timeout", 30.0, 1), trial(6, "ok_useful", 3.0, 1, 20),
        trial(7, "network", 0.1, 1, 35), trial(8, "refused", 14.0, 1, 50), trial(9, "ok_useful", 25.0, 2),
        trial(10, "ok_useful", 2.5, 2, 20),
    ]
    s = gr.summarize(trials, timezone.utc)
    assert s["counts"] == {"ok_useful": 4, "ok_noise": 1, "refused": 3, "timeout": 1, "network": 1}
    assert s["failure"] == (5, 10) and s["useless"] == (6, 10) and s["noise_when_answered"] == (1, 5)
    assert s["after_refusal"] == (1, 3)  # after 2: refused; after 3: ok_noise; after 8: ok_useful
    assert s["after_other"] == (4, 6)
    assert s["latency"]["refused"] == (13.0, 14.0) and s["latency"]["ok_useful"] == (2.5, 25.0)
    assert s["latency"]["network"] == (0.1, 0.1) and s["latency"]["all"] == (3.0, 30.0)
    assert s["over_budget"] == (2, 10)  # 25 s and 30 s; the budget is 20 s
    assert s["by_hour"] == {0: (4, 2, 3), 1: (4, 3, 3), 2: (2, 0, 0)}


def test_the_report_shows_the_numbers_and_their_intervals():
    trials = [trial(i + 1, "refused" if i % 4 == 0 else "ok_useful", 1.0 + i, i % 3) for i in range(8)]
    header = {"ticker": "AAPL", "company_name": "Apple", "days": 90, "trials": 100, "interval_s": 900.0,
              "timeout_s": 30.0, "git": "abc123", "pacing": "shared with desk runs (6 s apart)"}
    text = gr.render(header, trials, timezone.utc)
    lo, hi = gr.wilson(2, 8)
    assert f"| Failure: refused, timeout or network, of all trials | 2 / 8 | 25.0% | {100 * lo:.1f}% – " \
           f"{100 * hi:.1f}% |" in text
    assert "| refused | 2 | 25.0% | 1.00 s | 5.00 s |" in text
    assert "## By hour of day (UTC+00:00)" in text and "| 00 | 3 |" in text
    assert "8 of 100 trials" in text and "git abc123" in text and "no refusal marker" in text
    assert "Apple (earnings OR shares OR guidance) sourcelang:english" in text


def test_the_report_with_no_trials_yet_still_renders():
    header = {"ticker": "AAPL", "company_name": "Apple", "days": 90, "trials": 100, "interval_s": 900.0}
    text = gr.render(header, [], timezone.utc)
    assert "No trials logged yet" in text and "| all | 0 | – | – | – |" in text and "0 / 0" in text


def test_write_report_reads_the_log(tmp_path):
    fake = FakeClock()
    get, _ = scripted(fake, [(0.5, Resp(artlist("Apple shares")))])
    gr.run_trials(tmp_path, gr.run_request("AAPL"), trials=1, interval=900.0, clock=fake.clock(), get=get,
                  pace=False, say=lambda line: None)
    with (tmp_path / gr.LOG_FILE).open("a", encoding="utf-8") as handle:
        handle.write('{"kind": "trial", "n": 2, "cut sh')  # the job was killed mid-line
    path = gr.write_report(tmp_path, timezone.utc)
    text = path.read_text(encoding="utf-8")
    assert path.name == "report.md" and "1 of 1 trials" in text
    assert "| ok_useful | 1 | 100.0% | 0.50 s | 0.50 s |" in text


def test_cli_refuses_settings_that_would_load_gdelt_hard(capsys):
    with pytest.raises(SystemExit):
        gr.main(["run", "--out", "x", "--interval", "5"])
    assert "--interval must be 60-86400" in capsys.readouterr().err


STRICT = {  # the rule as Karan froze it in the 16 Dec job's log (the report reads its terms from the log)
    "kind": "rule", "name": "strict", "frozen_at": "2026-12-16T19:19:42Z", "trials_logged_before": 1,
    "requested_by": "Karan, 16 Dec 2026", "headline_must_name": ["Apple", "AAPL"],
    "and_one_of": ["shares", "stock", "earnings", "revenue", "guidance", "iPhone", "Tim Cook", "Apple Inc"],
    "never_counts_if_names": ["Apple TV", "Apple Music"], "matching": "whole words, any case; 'Apple Inc.' counts",
}


@pytest.mark.parametrize("title, passes", [
    ("Apple shares rise after earnings", True),
    ("AAPL stock slips in early trade", True),
    ("Apple Inc. files its annual report", True),
    ("Apple CEO Tim Cook  meets suppliers", True),
    ("iPhone demand lifts Apple", True),
    ("apple REVENUE beats", True),
    ("Apple TV+ subscriptions lift services revenue", False),  # names Apple TV: never counts
    ("Apple Music price rise boosts revenue", False),
    ("Apple TV Monsterverse Prequel Gets Major Release Update", False),
    ("Apple stocks to watch", False),  # 'stocks' is not 'stock'
    ("Tim Cook speaks at a conference", False),  # no Apple or AAPL
    ("Pineapple earnings beat", False),
    ("Billionaire Warren Buffett leaves money for his family", False),
])
def test_strict_rule_as_frozen(title, passes):
    assert gr.strict_test(STRICT)(title) is passes


def test_strict_rule_moves_only_ok_trials():
    passes = gr.strict_test(STRICT)
    assert gr.strict_class({"class": "ok_useful", "titles": ["Apple TV show renewed"]}, passes) == "ok_noise"
    assert gr.strict_class({"class": "ok_noise", "titles": ["AAPL stock jumps"]}, passes) == "ok_useful"
    assert gr.strict_class({"class": "refused"}, passes) == "refused"


def test_summary_side_by_side_and_5xx_apart():
    trials = [
        {**trial(1, "ok_useful", 1.0, 0), "titles": ["Apple shares rise"]},
        {**trial(2, "ok_useful", 2.0, 0, 20), "titles": ["Apple TV show renewed", "Buffett will"]},
        {**trial(3, "ok_noise", 3.0, 1), "titles": ["Jane Austen Christmas"]},
        {**trial(4, "network", 4.0, 1, 20), "status": 503},
        {**trial(5, "network", 5.0, 1, 35), "status": None},
        {**trial(6, "network", 6.0, 2), "status": 200},  # a 200 with a body that is not JSON
    ]
    s = gr.summarize(trials, timezone.utc, rule=STRICT)
    assert s["strict"] == {"ok_useful": 1, "ok_noise": 2, "useless": (5, 6), "noise_when_answered": (2, 3)}
    assert s["useless"] == (4, 6) and s["noise_when_answered"] == (1, 3)
    assert s["network_5xx"] == (1, 6) and s["network_other"] == (2, 6) and s["failure"] == (3, 6)
    assert s["latency"]["network_5xx"] == (4.0, 4.0) and s["latency"]["network_other"] == (5.0, 6.0)
    assert s["by_hour_strict"] == {0: 1, 1: 3, 2: 1}
    text = gr.render({"ticker": "AAPL", "company_name": "Apple", "days": 90, "trials": 100, "interval_s": 900.0},
                     trials, timezone.utc, rule=STRICT)
    assert "| ok_useful trials | 2 | 1 |" in text and "| network: HTTP 5xx | 1 |" in text
    assert f"| Useless: anything but ok_useful, of all trials (95% Wilson) | 4 / 6, 66.7% (" in text
    assert "frozen in the log at 2026-12-16T19:19:42Z, after 1 trial(s)" in text
    assert "first attempts only" in text and "| Useless, lenient | Useless, strict |" in text
    assert "Whole words, any case; 'Apple Inc.' counts." in text  # the frozen wording, case kept


def test_report_without_a_frozen_rule_says_so():
    text = gr.render({"ticker": "AAPL", "company_name": "Apple", "trials": 100, "interval_s": 900.0},
                     [trial(1, "ok_useful", 1.0, 0)], timezone.utc)
    assert "No strict rule is frozen in this log." in text


def test_write_report_uses_the_rule_line_in_the_log(tmp_path):
    fake = FakeClock()
    get, _ = scripted(fake, [(0.5, Resp(artlist("Apple TV show renewed"))), (0.5, Resp(artlist("AAPL stock up")))])
    req = gr.run_request("AAPL")
    gr.run_trials(tmp_path, req, trials=1, interval=900.0, clock=fake.clock(), get=get, pace=False,
                  say=lambda line: None)
    gr.append(tmp_path / gr.LOG_FILE, STRICT)
    header, trials = gr.read_log(tmp_path / gr.LOG_FILE)  # the job's own reader skips the rule line
    assert len(trials) == 1 and header["kind"] == "header"
    text = gr.write_report(tmp_path, timezone.utc).read_text(encoding="utf-8")
    assert "| ok_useful trials | 1 | 0 |" in text
