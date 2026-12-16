"""B4: `doji connect`, offline. Provider model lists come from a fake transport; Claude Code from a fake runner."""
from __future__ import annotations

import json
import subprocess

import pytest

from stockdesk import cli, connect
from stockdesk.engine import adapters
from test_engine_adapters import ANTHROPIC_CANARY, OPENAI_CANARY, PROVIDER_ENV, FakeResponse, Transport


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in PROVIDER_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(adapters.shutil, "which", lambda name: None)   # no Claude Code unless a test installs one


@pytest.fixture
def http(monkeypatch):
    def install(*answers):
        t = Transport(*answers)
        monkeypatch.setattr(adapters, "_post", t("POST"))
        monkeypatch.setattr(adapters, "_get", t("GET"))
        return t
    return install


@pytest.fixture
def claude(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append({"argv": argv, **kwargs})
        return subprocess.CompletedProcess(argv, 0, "2.1.0 (Claude Code)\n", "")
    monkeypatch.setattr(adapters.shutil, "which", lambda name: "/opt/test/bin/claude" if name == "claude" else None)
    monkeypatch.setattr(adapters.ClaudeCodeAdapter, "_run", staticmethod(run))
    return calls


def run_json(capsys, *argv):
    code = connect.main(["--json", *argv])
    return code, json.loads(capsys.readouterr().out)


def test_nothing_configured_makes_no_request_and_is_not_ok(http, capsys):
    t = http()
    code, out = run_json(capsys)
    assert code == 1 and out["ok"] is False and t.calls == []
    assert [a["id"] for a in out["adapters"]] == ["anthropic", "openai-compatible", "claude-code"]
    assert all(a["models_ok"] is None and a["models"] == [] for a in out["adapters"])


def test_models_are_listed_from_the_provider_whose_key_is_set(monkeypatch, http, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    t = http(FakeResponse(200, {"data": [{"id": "claude-x"}, {"id": "claude-y"}]}))
    code, out = run_json(capsys)
    anthropic, openai, _ = out["adapters"]
    assert code == 0 and out["ok"] is True
    assert anthropic["models"] == ["claude-x", "claude-y"] and anthropic["models_ok"] is True
    assert anthropic["models_source"] == "provider" and anthropic["key_present"] is True
    assert openai["models_ok"] is None                       # no OpenAI key: never contacted (rule 10)
    assert [c["url"] for c in t.calls] == ["https://api.anthropic.com/v1/models?limit=100"]
    assert isinstance(anthropic["ms"], float)


def test_a_provider_error_is_typed_and_redacted(monkeypatch, http, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    http(FakeResponse(401, {"error": {"message": f"Incorrect API key provided: {OPENAI_CANARY}"}}))
    code, out = run_json(capsys)
    openai = out["adapters"][1]
    assert code == 1 and openai["models_ok"] is False and openai["detail"].count("auth_missing") == 1
    assert OPENAI_CANARY not in json.dumps(out)


def test_local_ollama_is_listed_without_a_key(monkeypatch, http, capsys):
    monkeypatch.setenv("DOJI_OPENAI_BASE_URL", "http://127.0.0.1:11434/v1")
    t = http(FakeResponse(200, {"data": [{"id": "llama3"}]}))
    code, out = run_json(capsys, "--adapter", "openai-compatible")
    assert code == 0 and out["adapters"][0]["models"] == ["llama3"]
    assert t.calls[0]["url"] == "http://127.0.0.1:11434/v1/models" and "authorization" not in t.calls[0]["headers"]


def test_offline_never_asks_a_provider(monkeypatch, http, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    t = http()
    code, out = run_json(capsys, "--offline")
    assert t.calls == [] and code == 1
    assert all("--offline" in a["detail"] for a in out["adapters"][:2])
    assert all(a["key_present"] is True for a in out["adapters"][:2])


def test_claude_code_installed_is_ready_with_its_aliases(claude, capsys):
    code, out = run_json(capsys, "--adapter", "claude-code")
    cc = out["adapters"][0]
    assert code == 0 and cc["installed"] is True and cc["signed_in"] == "unknown"
    assert cc["models"] == ["sonnet", "opus", "haiku"] and cc["models_source"] == "aliases"
    assert cc["version"] == "2.1.0 (Claude Code)"
    assert [c["argv"] for c in claude] == [["/opt/test/bin/claude", "--version"]]   # never a model call
    assert set(claude[0]["env"]) <= set(adapters._CLI_ENV)


def test_text_output_names_each_adapter_and_never_the_key(monkeypatch, http, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    http(FakeResponse(200, {"data": [{"id": f"m{i}"} for i in range(10)]}))
    assert connect.main([]) == 0
    text = capsys.readouterr().out
    assert "READY  anthropic" in text and "(+2 more)" in text and "NO     openai-compatible" in text
    assert ANTHROPIC_CANARY not in text and "At least one AI account is ready." in text


def test_nothing_ready_says_where_keys_come_from(capsys):
    assert connect.main(["--offline"]) == 1
    assert "DOJI never stores them" in capsys.readouterr().out


def test_connect_writes_nothing(monkeypatch, http, capsys, _isolated_home, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    http(FakeResponse(200, {"data": [{"id": "claude-x"}]}))
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    connect.main(["--json"])
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before


def test_unknown_adapter_is_refused(capsys):
    assert connect.main(["--adapter", "chatgpt-login"]) == 1


def test_doji_connect_is_a_cli_command(monkeypatch, capsys):
    assert cli.main(["connect", "--offline", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_connect_warns_when_claude_code_would_bill_the_api_key(monkeypatch, claude, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    monkeypatch.setenv(adapters.PASS_API_KEY_SETTING, "1")
    assert connect.main(["--adapter", "claude-code"]) == 0
    text = capsys.readouterr().out
    assert "WARNING: DOJI_CLAUDE_CODE_PASS_API_KEY is on" in text and ANTHROPIC_CANARY not in text
    code, out = run_json(capsys, "--adapter", "claude-code")
    assert "bills that key" in out["adapters"][0]["warning"]


def test_connect_has_no_warning_by_default(monkeypatch, claude, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    monkeypatch.delenv(adapters.PASS_API_KEY_SETTING, raising=False)
    code, out = run_json(capsys, "--adapter", "claude-code")
    assert out["adapters"][0]["warning"] == ""
