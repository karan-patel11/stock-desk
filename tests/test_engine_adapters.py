"""B4: model adapters (engine/adapters.py), offline. HTTP goes through a fake transport (adapters._post/_get), the
Claude Code CLI through a fake subprocess runner; no request leaves the machine (conftest blocks sockets).

Gate (BUILD_PLAN B4): mocked transport tests; the Claude Code subprocess env holds no other provider's key and its
cwd is empty; redaction tests.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import requests

from stockdesk.engine import adapters
from stockdesk.engine.adapters import AdapterError

# Canary values: shaped like real keys so both redaction paths (env value and key shape) are exercised.
ANTHROPIC_CANARY = "sk-ant-CANARY0000000000000000"
OPENAI_CANARY = "sk-CANARYopenai00000000000000"
GEMINI_CANARY = "AIzaCANARYgemini000000000000000"
SLACK_CANARY = "xoxb-CANARY-0000000000"

PROVIDER_ENV = ("DOJI_ANTHROPIC_API_KEY", "STOCKDESK_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY",
                "DOJI_OPENAI_API_KEY", "STOCKDESK_OPENAI_API_KEY", "DOJI_GEMINI_API_KEY", "STOCKDESK_GEMINI_API_KEY",
                "OPENAI_API_KEY", "DOJI_OPENAI_BASE_URL", "STOCKDESK_OPENAI_BASE_URL", "GEMINI_API_KEY",
                "SLACK_BOT_TOKEN", "DOJI_SMTP_PASSWORD", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME",
                "DOJI_CLAUDE_CODE_PASS_API_KEY")


@pytest.fixture(autouse=True)
def _clean_provider_env(monkeypatch):
    for name in PROVIDER_ENV:
        monkeypatch.delenv(name, raising=False)


# ---------------- fake HTTP transport ----------------

class FakeResponse:
    def __init__(self, status=200, body=None, text=None, headers=None):
        self.status_code = status
        self._body = body
        self.text = text if text is not None else (json.dumps(body) if body is not None else "")
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise requests.JSONDecodeError("Expecting value", self.text, 0)
        return self._body


class Transport:
    """Records each request and answers from a queue (an Exception item is raised)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[dict] = []

    def __call__(self, method):
        def send(url, **kwargs):
            self.calls.append({"method": method, "url": url, **kwargs})
            item = self.answers.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return send


@pytest.fixture
def http(monkeypatch):
    def install(*answers):
        t = Transport(*answers)
        monkeypatch.setattr(adapters, "_post", t("POST"))
        monkeypatch.setattr(adapters, "_get", t("GET"))
        return t
    return install


ANTHROPIC_OK = {"model": "claude-test-1", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Hello "}, {"type": "tool_use", "id": "x"},
                            {"type": "text", "text": "world"}],
                "usage": {"input_tokens": 12, "output_tokens": 3}}
OPENAI_OK = {"model": "gpt-test", "choices": [{"message": {"content": "Hi"}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 9, "completion_tokens": 1}}


def call(adapter, **over):
    kwargs = dict(run_id="r-20261216-01", role="technical", system="SYS", user="STEP: round1\nUSER",
                  max_output_tokens=500, timeout_s=30, model="m-1")
    kwargs.update(over)
    return adapter.complete(**kwargs)


# ---------------- redaction ----------------

@pytest.mark.parametrize("secret", [ANTHROPIC_CANARY, OPENAI_CANARY, GEMINI_CANARY, SLACK_CANARY,
                                    "sk-ant-api03-FAKEnotreal0000", "sk-proj-FAKEnotarealkey00000",
                                    "AIzaSyFAKEnotarealkey0000000000", "xoxp-FAKE-notareal-00"])
def test_redact_strips_key_shapes(secret):
    out = adapters.redact(f"error near {secret} in body")
    assert secret not in out and "[redacted]" in out and out.startswith("error near ")


@pytest.mark.parametrize("name", ["MY_SERVICE_KEY", "SOME_TOKEN", "APP_SECRET"])
def test_redact_strips_values_of_secret_named_env_vars(monkeypatch, name):
    monkeypatch.setenv(name, "plainvalue-no-shape-42")
    assert adapters.redact("got plainvalue-no-shape-42 back") == "got [redacted] back"


def test_redact_leaves_short_values_and_other_env_vars_alone(monkeypatch):
    monkeypatch.setenv("TINY_KEY", "abc")          # under 8 characters: too short to be a secret, too common to strip
    monkeypatch.setenv("SEC_USER_AGENT", "DojiTest contact")
    text = "abc DojiTest contact sk-short"
    assert adapters.redact(text) == text


def test_redact_accepts_any_object():
    assert adapters.redact({"k": ANTHROPIC_CANARY}) == "{'k': '[redacted]'}"


def test_adapter_error_redacts_detail_and_message(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "plain-openai-value-1234")
    err = AdapterError("bad_output", f"echo plain-openai-value-1234 and {ANTHROPIC_CANARY}", retry_after_s=3)
    for text in (err.detail, str(err)):
        assert "plain-openai-value-1234" not in text and ANTHROPIC_CANARY not in text
    assert str(err).startswith("bad_output: ") and err.code == "bad_output" and err.retry_after_s == 3


def test_adapter_error_refuses_an_unknown_code():
    with pytest.raises(AssertionError):
        AdapterError("no_such_code", "x")


# ---------------- HTTP error mapping ----------------

@pytest.mark.parametrize("status,code", [(401, "auth_missing"), (403, "auth_missing"), (429, "rate_limited"),
                                         (408, "timeout"), (504, "timeout"), (500, "provider_unavailable"),
                                         (503, "provider_unavailable"), (529, "provider_unavailable"),
                                         (400, "bad_output"), (404, "bad_output")])
def test_http_status_maps_to_a_typed_error(status, code):
    err = adapters._http_error(FakeResponse(status, {"error": {"message": "nope"}}), "P")
    assert err.code == code
    if code != "rate_limited":
        assert str(status) in err.detail


def test_retry_after_is_read_on_429_and_5xx():
    assert adapters._http_error(FakeResponse(429, {}, headers={"retry-after": "7"}), "P").retry_after_s == 7.0
    assert adapters._http_error(FakeResponse(503, {}, headers={"Retry-After": "2.5"}), "P").retry_after_s == 2.5
    assert adapters._http_error(FakeResponse(429, {}, headers={"retry-after": "soon"}), "P").retry_after_s is None
    assert adapters._http_error(FakeResponse(429, {}), "P").retry_after_s is None


def test_a_4xx_message_is_kept_and_redacted():
    err = adapters._http_error(FakeResponse(400, {"error": {"message": f"bad key {OPENAI_CANARY}"}}), "P")
    assert err.code == "bad_output" and "bad key [redacted]" in err.detail and OPENAI_CANARY not in str(err)


def test_a_4xx_body_that_is_not_json_is_cut_to_200_characters():
    err = adapters._http_error(FakeResponse(400, None, text="x" * 500), "P")
    assert err.code == "bad_output" and err.detail.count("x") == 200


# ---------------- Anthropic ----------------

def test_anthropic_without_a_key_fails_before_any_request(http):
    t = http()
    with pytest.raises(AdapterError) as caught:
        call(adapters.AnthropicAdapter())
    assert caught.value.code == "auth_missing" and t.calls == []


def test_anthropic_key_precedence_doji_then_stockdesk_then_vendor(monkeypatch, http):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "vendor-key-00000000")
    monkeypatch.setenv("STOCKDESK_ANTHROPIC_API_KEY", "stockdesk-key-0000")
    t = http(FakeResponse(200, ANTHROPIC_OK))
    call(adapters.AnthropicAdapter())
    assert t.calls[0]["headers"]["x-api-key"] == "stockdesk-key-0000"
    monkeypatch.setenv("DOJI_ANTHROPIC_API_KEY", "doji-key-000000000")
    t = http(FakeResponse(200, ANTHROPIC_OK))
    call(adapters.AnthropicAdapter())
    assert t.calls[0]["headers"]["x-api-key"] == "doji-key-000000000"


def test_anthropic_request_shape_and_reply(monkeypatch, http):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    t = http(FakeResponse(200, ANTHROPIC_OK))
    out = call(adapters.AnthropicAdapter(), timeout_s=12)
    req = t.calls[0]
    assert req["method"] == "POST" and req["url"] == "https://api.anthropic.com/v1/messages" and req["timeout"] == 12
    assert req["headers"]["anthropic-version"] == "2023-06-01"
    assert req["json"] == {"model": "m-1", "max_tokens": 500, "system": [{"type": "text", "text": "SYS"}],
                           "messages": [{"role": "user", "content": "STEP: round1\nUSER"}]}
    assert "tools" not in req["json"]                                    # models have no tools (rule 7)
    assert out.text == "Hello world" and out.model == "claude-test-1"   # text parts only, joined
    assert (out.input_tokens, out.output_tokens, out.cost_usd) == (12, 3, None)
    assert isinstance(out.latency_ms, int) and out.latency_ms >= 0


def test_anthropic_hitting_the_token_cap_is_bad_output(monkeypatch, http):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    http(FakeResponse(200, dict(ANTHROPIC_OK, stop_reason="max_tokens")))
    with pytest.raises(AdapterError, match="500-token cap") as caught:
        call(adapters.AnthropicAdapter())
    assert caught.value.code == "bad_output"


@pytest.mark.parametrize("answer,code", [
    (requests.Timeout("read timed out"), "timeout"),
    (requests.ConnectionError(f"refused for {ANTHROPIC_CANARY}"), "provider_unavailable"),
    (FakeResponse(200, None, text="<html>"), "bad_output"),
    (FakeResponse(401, {"error": {"message": "invalid x-api-key"}}), "auth_missing"),
    (FakeResponse(429, {}, headers={"retry-after": "30"}), "rate_limited"),
    (FakeResponse(529, {}), "provider_unavailable"),
])
def test_anthropic_failures_are_typed_and_never_carry_the_key(monkeypatch, http, answer, code):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    http(answer)
    with pytest.raises(AdapterError) as caught:
        call(adapters.AnthropicAdapter())
    assert caught.value.code == code and ANTHROPIC_CANARY not in str(caught.value)
    assert caught.value.__cause__ is None or code == "bad_output"   # `from None`: no traceback text with the key


def test_anthropic_lists_models_from_the_provider(monkeypatch, http):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    t = http(FakeResponse(200, {"data": [{"id": "claude-b"}, {"id": "claude-a"}, {"type": "model"}]}))
    assert adapters.AnthropicAdapter().list_models() == ["claude-b", "claude-a"]
    assert t.calls[0]["method"] == "GET" and t.calls[0]["url"].startswith("https://api.anthropic.com/v1/models")


def test_anthropic_detect_reports_presence_never_the_key(monkeypatch):
    status = adapters.AnthropicAdapter().detect()
    assert (status.id, status.installed, status.signed_in, status.key_present) == ("anthropic", True, "n/a", False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    status = adapters.AnthropicAdapter().detect()
    assert status.key_present is True and ANTHROPIC_CANARY not in repr(status)


# ---------------- OpenAI-compatible ----------------

def test_openai_without_a_key_on_a_remote_base_fails_before_any_request(http):
    t = http()
    with pytest.raises(AdapterError) as caught:
        call(adapters.OpenAICompatibleAdapter())
    assert caught.value.code == "auth_missing" and t.calls == []


def test_openai_request_shape_and_reply(monkeypatch, http):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    t = http(FakeResponse(200, OPENAI_OK))
    out = call(adapters.OpenAICompatibleAdapter())
    req = t.calls[0]
    assert req["url"] == "https://api.openai.com/v1/chat/completions"
    assert req["headers"]["authorization"] == f"Bearer {OPENAI_CANARY}"
    assert req["json"] == {"model": "m-1", "max_tokens": 500,
                           "messages": [{"role": "system", "content": "SYS"},
                                        {"role": "user", "content": "STEP: round1\nUSER"}]}
    assert (out.text, out.model, out.input_tokens, out.output_tokens) == ("Hi", "gpt-test", 9, 1)


def test_gemini_key_and_base_url_from_env(monkeypatch, http):
    monkeypatch.setenv("DOJI_GEMINI_API_KEY", GEMINI_CANARY)
    monkeypatch.setenv("DOJI_OPENAI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
    t = http(FakeResponse(200, OPENAI_OK))
    call(adapters.OpenAICompatibleAdapter())
    assert t.calls[0]["url"] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert t.calls[0]["headers"]["authorization"] == f"Bearer {GEMINI_CANARY}"


def test_local_ollama_needs_no_key_and_sends_none(monkeypatch, http):
    monkeypatch.setenv("DOJI_OPENAI_BASE_URL", "http://localhost:11434/v1")
    t = http(FakeResponse(200, OPENAI_OK))
    call(adapters.OpenAICompatibleAdapter())
    assert "authorization" not in t.calls[0]["headers"]
    assert adapters.OpenAICompatibleAdapter().detect().key_present is True


def test_openai_hitting_the_token_cap_is_bad_output(monkeypatch, http):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    http(FakeResponse(200, {"choices": [{"message": {"content": "cut"}, "finish_reason": "length"}]}))
    with pytest.raises(AdapterError, match="token cap"):
        call(adapters.OpenAICompatibleAdapter())


@pytest.mark.parametrize("body", [{}, {"choices": []}, {"choices": ["x"]}, {"choices": [{}]}])
def test_openai_unexpected_body_is_bad_output(monkeypatch, http, body):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    http(FakeResponse(200, body))
    with pytest.raises(AdapterError) as caught:
        call(adapters.OpenAICompatibleAdapter())
    assert caught.value.code == "bad_output"


def test_openai_null_content_is_empty_text(monkeypatch, http):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    http(FakeResponse(200, {"choices": [{"message": {"content": None}, "finish_reason": "stop"}]}))
    assert call(adapters.OpenAICompatibleAdapter()).text == ""


@pytest.mark.parametrize("answer,code", [(requests.Timeout(), "timeout"),
                                         (requests.ConnectionError(), "provider_unavailable"),
                                         (FakeResponse(403, {"error": {"message": OPENAI_CANARY}}), "auth_missing")])
def test_openai_failures_are_typed_and_never_carry_the_key(monkeypatch, http, answer, code):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    http(answer)
    with pytest.raises(AdapterError) as caught:
        call(adapters.OpenAICompatibleAdapter())
    assert caught.value.code == code and OPENAI_CANARY not in str(caught.value)


def test_openai_lists_models_sorted(monkeypatch, http):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_CANARY)
    t = http(FakeResponse(200, {"data": [{"id": "b"}, {"id": "a"}, {}]}))
    assert adapters.OpenAICompatibleAdapter().list_models() == ["a", "b"]
    assert t.calls[0]["url"] == "https://api.openai.com/v1/models"


# ---------------- Claude Code CLI ----------------

class FakeCLI:
    """Stands in for subprocess.run. Records argv, env, cwd (and whether it was empty) and stdin."""

    def __init__(self, stdout="", returncode=0, stderr="", raises=None):
        self.stdout, self.returncode, self.stderr, self.raises = stdout, returncode, stderr, raises
        self.calls: list[dict] = []

    def __call__(self, argv, **kwargs):
        cwd = kwargs.get("cwd")
        seen = {"argv": argv, **kwargs}
        if cwd:
            seen["cwd_listing"] = sorted(os.listdir(cwd))
            seen["cwd_existed"] = Path(cwd).is_dir()
        self.calls.append(seen)
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, self.stderr)


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setattr(adapters.shutil, "which", lambda name: "/opt/test/bin/claude" if name == "claude" else None)

    def install(**kw):
        fake = FakeCLI(**kw)
        adapter = adapters.ClaudeCodeAdapter()
        adapter._run = fake
        return adapter, fake
    return install


CC_OK = json.dumps({"type": "result", "is_error": False, "result": "Theo here.", "total_cost_usd": 0.0123,
                    "usage": {"input_tokens": 40, "output_tokens": 5}})


def test_claude_code_argv_disables_every_tool_and_session():
    adapter = adapters.ClaudeCodeAdapter()
    adapter._path = lambda: "/opt/test/bin/claude"
    assert adapter.argv("SYS", "sonnet") == [
        "/opt/test/bin/claude", "-p", "--output-format", "json", "--tools", "", "--disallowedTools", "*",
        "--strict-mcp-config", "--no-session-persistence", "--max-turns", "1",
        "--system-prompt", "SYS", "--model", "sonnet"]


def test_claude_code_env_holds_no_other_providers_key(monkeypatch, cli):
    """Gate: only the listed vars reach the subprocess; OpenAI, Gemini, Slack, SMTP and DOJI_* keys never do."""
    for name, value in (("OPENAI_API_KEY", OPENAI_CANARY), ("DOJI_OPENAI_API_KEY", OPENAI_CANARY),
                        ("STOCKDESK_OPENAI_API_KEY", OPENAI_CANARY), ("DOJI_GEMINI_API_KEY", GEMINI_CANARY),
                        ("STOCKDESK_GEMINI_API_KEY", GEMINI_CANARY), ("GEMINI_API_KEY", GEMINI_CANARY),
                        ("SLACK_BOT_TOKEN", SLACK_CANARY), ("DOJI_SMTP_PASSWORD", "smtp-pass-canary-1"),
                        ("DOJI_ANTHROPIC_API_KEY", ANTHROPIC_CANARY), ("AWS_SECRET_ACCESS_KEY", "aws-canary-123456"),
                        ("DOJI_OPENAI_BASE_URL", "https://example.invalid/v1")):
        monkeypatch.setenv(name, value)
    adapter, fake = cli(stdout=CC_OK)
    call(adapter, model="sonnet")
    env = fake.calls[0]["env"]
    assert set(env) <= set(adapters._CLI_ENV)
    blob = json.dumps(env)
    for canary in (OPENAI_CANARY, GEMINI_CANARY, SLACK_CANARY, "smtp-pass-canary-1", ANTHROPIC_CANARY,
                   "aws-canary-123456", "example.invalid"):
        assert canary not in blob
    assert env["HOME"] == os.environ["HOME"]                  # Claude Code finds its own sign-in; DOJI never reads it


def test_claude_code_env_is_the_allow_list_only(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("RANDOM_THING", "x")
    env = adapters.cli_env()
    assert env["PATH"] == "/usr/bin" and "RANDOM_THING" not in env and set(env) <= set(adapters._CLI_ENV)


def test_claude_code_runs_in_an_empty_temporary_cwd_removed_afterwards(cli):
    """Gate: the working directory exists, is empty during the call, is not the repo or home, and is gone after."""
    adapter, fake = cli(stdout=CC_OK)
    call(adapter)
    seen = fake.calls[0]
    assert seen["cwd_existed"] and seen["cwd_listing"] == []
    assert Path(seen["cwd"]).name.startswith("doji-cc-")
    assert Path(seen["cwd"]).resolve() != Path.cwd().resolve() and seen["cwd"] != os.environ["HOME"]
    assert not Path(seen["cwd"]).exists()


def test_claude_code_prompt_goes_on_stdin_not_argv(cli):
    adapter, fake = cli(stdout=CC_OK)
    call(adapter, user="STEP: round1\nsecret-ish user text")
    seen = fake.calls[0]
    assert seen["input"] == "STEP: round1\nsecret-ish user text"
    assert not any("secret-ish" in part for part in seen["argv"])
    assert seen["timeout"] == 30 and seen["text"] is True and seen["capture_output"] is True


def test_claude_code_reply_is_parsed(cli):
    adapter, _ = cli(stdout=CC_OK)
    out = call(adapter, model="haiku")
    assert (out.text, out.model, out.input_tokens, out.output_tokens, out.cost_usd) == (
        "Theo here.", "haiku", 40, 5, 0.0123)


def test_claude_code_missing_optional_fields_are_none(cli):
    adapter, _ = cli(stdout=json.dumps({"result": "ok"}))
    out = call(adapter)
    assert (out.text, out.input_tokens, out.output_tokens, out.cost_usd) == ("ok", None, None, None)


@pytest.mark.parametrize("kw,code", [
    (dict(stdout=json.dumps({"is_error": True, "result": "Invalid API key · Please run /login"}), returncode=1),
     "auth_missing"),
    (dict(stdout="", returncode=1, stderr="Not authenticated. Log in first."), "auth_missing"),
    (dict(stdout=json.dumps({"is_error": True, "result": "Claude usage limit reached; rate limit resets 5pm"})),
     "rate_limited"),
    (dict(stdout="not json at all", returncode=2, stderr="boom"), "provider_unavailable"),
    (dict(stdout=json.dumps({"result": 42})), "provider_unavailable"),
    (dict(stdout=json.dumps({"is_error": True, "result": "something odd"})), "provider_unavailable"),
    (dict(raises=subprocess.TimeoutExpired(["claude"], 30)), "timeout"),
    (dict(raises=PermissionError("not executable")), "provider_unavailable"),
])
def test_claude_code_failures_are_typed(cli, kw, code):
    adapter, _ = cli(**kw)
    with pytest.raises(AdapterError) as caught:
        call(adapter)
    assert caught.value.code == code


def test_claude_code_error_text_is_redacted(monkeypatch, cli):
    monkeypatch.setenv("SOME_TOKEN", "plain-token-value-99")
    adapter, _ = cli(stdout="", returncode=3, stderr=f"failed with {ANTHROPIC_CANARY} and plain-token-value-99")
    with pytest.raises(AdapterError) as caught:
        call(adapter)
    assert ANTHROPIC_CANARY not in str(caught.value) and "plain-token-value-99" not in str(caught.value)


def test_claude_code_not_installed(monkeypatch):
    monkeypatch.setattr(adapters.shutil, "which", lambda name: None)
    adapter = adapters.ClaudeCodeAdapter()
    status = adapter.detect()
    assert (status.installed, status.signed_in, status.version) == (False, "unknown", None)
    with pytest.raises(AdapterError) as caught:
        call(adapter)
    assert caught.value.code == "auth_missing" and "not installed" in caught.value.detail


def test_claude_code_detect_reads_the_version_with_the_minimal_env(cli):
    adapter, fake = cli(stdout="2.1.0 (Claude Code)\n")
    status = adapter.detect()
    assert (status.installed, status.signed_in, status.version) == (True, "unknown", "2.1.0 (Claude Code)")
    assert fake.calls[0]["argv"] == ["/opt/test/bin/claude", "--version"]
    assert set(fake.calls[0]["env"]) <= set(adapters._CLI_ENV)


def test_claude_code_detect_survives_a_broken_binary(cli):
    adapter, _ = cli(raises=OSError("bad binary"))
    assert adapter.detect().version is None


def test_claude_code_models_are_its_own_aliases():
    assert adapters.ClaudeCodeAdapter().list_models() == ["sonnet", "opus", "haiku"]


# ---------------- scripted ----------------

def test_scripted_replays_by_role_and_step_then_repeats_the_last():
    adapter = adapters.ScriptedAdapter({"technical:round1": ["one", "two"], "technical": ["fallback"]})
    assert [call(adapter).text for _ in range(3)] == ["one", "two", "two"]
    assert call(adapter, user="STEP: repair\nx").text == "fallback"
    assert [c["step"] for c in adapter.calls] == ["round1", "round1", "round1", "repair"]


def test_scripted_callable_and_exception_items():
    boom = AdapterError("rate_limited", "scripted limit", retry_after_s=1)
    adapter = adapters.ScriptedAdapter({"chief": [lambda user: user.upper(), boom]})
    assert call(adapter, role="chief", user="STEP: verdict\nq").text == "STEP: VERDICT\nQ"
    with pytest.raises(AdapterError) as caught:
        call(adapter, role="chief")
    assert caught.value is boom


def test_scripted_without_an_entry_is_bad_output():
    with pytest.raises(AdapterError) as caught:
        call(adapters.ScriptedAdapter({}))
    assert caught.value.code == "bad_output" and "technical:round1" in caught.value.detail


def test_scripted_step_hint_needs_a_step_line():
    assert adapters._step_hint("STEP: round2\n...") == "round2"
    assert adapters._step_hint("no step here") == "unknown"


# ---------------- registry and transport ----------------

def test_get_returns_each_real_adapter_and_refuses_unknown_ids():
    assert isinstance(adapters.get("anthropic"), adapters.AnthropicAdapter)
    assert isinstance(adapters.get("openai-compatible"), adapters.OpenAICompatibleAdapter)
    assert isinstance(adapters.get("claude-code"), adapters.ClaudeCodeAdapter)
    with pytest.raises(AdapterError):
        adapters.get("gpt-browser-login")


def test_real_transport_uses_one_keep_alive_session_per_thread(monkeypatch):
    seen = []
    monkeypatch.setattr(requests.Session, "request",
                        lambda self, method, url, **kw: seen.append((id(self), method, url)) or FakeResponse(200, {}))
    monkeypatch.setattr(adapters, "_SESSION", adapters.threading.local())
    adapters._send("GET", "https://a.invalid/x")
    adapters._send("POST", "https://a.invalid/y", json={})
    assert seen[0][0] == seen[1][0] and [s[1] for s in seen] == ["GET", "POST"]


# ---------------- defects found while writing the tests above (fixed in the same commit as these tests) ---------

@pytest.mark.parametrize("body", [{"error": "model 'llama9' not found"}, ["unexpected"], "just a string", {"error": 5}])
def test_a_4xx_body_of_any_json_shape_is_bad_output_not_a_crash(body):
    """Ollama answers {"error": "<message>"}; other shapes must not raise AttributeError either."""
    err = adapters._http_error(FakeResponse(404, body), "P")
    assert err.code == "bad_output" and "404" in err.detail
    if isinstance(body, dict) and isinstance(body["error"], str):
        assert "llama9" in err.detail


@pytest.mark.parametrize("make,env", [(adapters.AnthropicAdapter, ("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)),
                                      (adapters.OpenAICompatibleAdapter, ("OPENAI_API_KEY", OPENAI_CANARY))])
@pytest.mark.parametrize("answer", [FakeResponse(200, None, text="<html>"), FakeResponse(200, ["a"]),
                                    FakeResponse(200, {"data": "nope"}), FakeResponse(200, {"data": ["m"]})])
def test_list_models_with_an_unexpected_body_is_bad_output(monkeypatch, http, make, env, answer):
    monkeypatch.setenv(*env)
    http(answer)
    with pytest.raises(AdapterError) as caught:
        make().list_models()
    assert caught.value.code == "bad_output"


@pytest.mark.parametrize("make,env", [(adapters.AnthropicAdapter, ("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)),
                                      (adapters.OpenAICompatibleAdapter, ("OPENAI_API_KEY", OPENAI_CANARY))])
def test_list_models_timeout_is_typed(monkeypatch, http, make, env):
    monkeypatch.setenv(*env)
    http(requests.Timeout())
    with pytest.raises(AdapterError) as caught:
        make().list_models()
    assert caught.value.code == "timeout"


@pytest.mark.parametrize("stdout", ["[]", "5", '"text"', "null"])
def test_claude_code_json_that_is_not_an_object_is_typed(cli, stdout):
    adapter, _ = cli(stdout=stdout)
    with pytest.raises(AdapterError) as caught:
        call(adapter)
    assert caught.value.code == "provider_unavailable"


def test_redact_strips_password_env_values(monkeypatch):
    """CONTEXT §13 passes DOJI_SMTP_PASSWORD by env (B9); it must never appear in an error either."""
    monkeypatch.setenv("DOJI_SMTP_PASSWORD", "hunter2-not-real-pw")
    assert adapters.redact("login failed for hunter2-not-real-pw") == "login failed for [redacted]"


# ---------------- DECISIONS A28: ANTHROPIC_API_KEY reaches Claude Code only with the explicit opt-in -------------

@pytest.fixture
def fresh_warning(monkeypatch):
    monkeypatch.setattr(adapters, "_warned", adapters.threading.Event())
    monkeypatch.delenv(adapters.PASS_API_KEY_SETTING, raising=False)


def test_claude_code_gets_no_anthropic_key_by_default(monkeypatch, cli, fresh_warning, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    adapter, fake = cli(stdout=CC_OK)
    call(adapter)
    assert "ANTHROPIC_API_KEY" not in fake.calls[0]["env"] and ANTHROPIC_CANARY not in json.dumps(fake.calls[0]["env"])
    assert "ANTHROPIC_API_KEY" not in adapters._CLI_ENV
    assert "bills that key" not in capsys.readouterr().err
    assert adapters.api_key_warning() == ""


@pytest.mark.parametrize("via", ["env", "config.env"])
def test_the_opt_in_passes_the_key_and_warns_once(monkeypatch, cli, fresh_warning, capsys, _isolated_home, via):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_CANARY)
    if via == "env":
        monkeypatch.setenv(adapters.PASS_API_KEY_SETTING, "1")
    else:
        (_isolated_home / "config.env").write_text(f"{adapters.PASS_API_KEY_SETTING}=yes\n")
    adapter, fake = cli(stdout=CC_OK)
    call(adapter)
    call(adapter)
    assert all(c["env"]["ANTHROPIC_API_KEY"] == ANTHROPIC_CANARY for c in fake.calls)
    err = capsys.readouterr().err
    assert err.count("bills that key") == 1 and ANTHROPIC_CANARY not in err
    assert "bills that key" in adapter.detect().detail


def test_the_opt_in_without_a_key_passes_nothing_and_does_not_warn(monkeypatch, cli, fresh_warning):
    monkeypatch.setenv(adapters.PASS_API_KEY_SETTING, "1")
    adapter, fake = cli(stdout=CC_OK)
    call(adapter)
    assert "ANTHROPIC_API_KEY" not in fake.calls[0]["env"] and adapters.api_key_warning() == ""


@pytest.mark.parametrize("value", ["0", "no", "false", ""])
def test_anything_but_yes_leaves_the_opt_in_off(monkeypatch, value):
    monkeypatch.setenv(adapters.PASS_API_KEY_SETTING, value)
    assert adapters.pass_api_key() is False
