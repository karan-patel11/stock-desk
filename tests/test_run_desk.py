"""doji run (B5): start, replay and resume from the command line, offline with the scripted desk."""
from __future__ import annotations

import pytest

from controller_world import LEDGER, Crash, CrashLog, fake_run_one, script
from stockdesk import cli, common, fund
from stockdesk.engine import adapters, connectors, events
from stockdesk.engine import controller as ctl


@pytest.fixture
def desk(monkeypatch):
    monkeypatch.setattr(connectors, "run_one", fake_run_one(LEDGER))
    monkeypatch.setattr(fund, "resolve_cik", lambda t: ("0000320187", "NIKE, Inc."))
    monkeypatch.setattr(adapters, "get", lambda adapter_id: adapters.ScriptedAdapter(script=script()))


def test_doji_run_prints_the_card_and_the_progress(desk, capsys):
    assert cli.main(["run", "NKE", "--adapter", "scripted", "--model", "m"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[1] == "Medium term: bullish (high confidence)"
    assert out.rstrip().endswith("Research only, not financial advice.")
    assert "fetch fund: ok, 3 entries" in err and "run finished: 6 model calls" in err


def test_doji_run_replay_says_byte_identical(desk, capsys):
    cli.main(["run", "NKE", "--adapter", "scripted", "--model", "m"])
    first = events.EventLog().list_runs()[0]["run_id"]
    capsys.readouterr()
    assert cli.main(["run", "--replay", first]) == 0
    out, err = capsys.readouterr()
    assert "byte-identical" in err and "Research only, not financial advice." in out


def test_doji_run_resume_finishes_an_open_run(desk, monkeypatch, capsys):
    crashed = ctl.Controller.start("NKE", "medium", "scripted", "m", log=CrashLog(after=12),
                                   adapter=adapters.ScriptedAdapter(script=script()), validate=lambda t: None)
    with pytest.raises(Crash):
        crashed.run_all()
    assert cli.main(["run", "--resume", crashed.run, "--adapter", "scripted"]) == 0
    assert "Medium term: bullish" in capsys.readouterr().out


def test_doji_run_needs_ticker_adapter_and_model(desk, capsys):
    assert cli.main(["run", "NKE"]) == 1
    assert "give TICKER, --adapter and --model" in capsys.readouterr().err


def test_doji_run_refuses_an_unknown_ticker(monkeypatch, capsys):
    def no_map(ticker):
        raise common.ToolError("no_data", f"{ticker} is not in the SEC ticker map")
    monkeypatch.setattr(fund, "resolve_cik", no_map)
    assert cli.main(["run", "ZZZZ", "--adapter", "anthropic", "--model", "m"]) == 1
    assert "not in the SEC ticker map" in capsys.readouterr().err
    assert events.EventLog().list_runs() == []
