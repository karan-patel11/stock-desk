"""Model adapters: text in, text out, no tools (system design 9.4, 10.1).

Credentials are read from the user's environment at call time and held only in local variables.
Nothing here writes a key anywhere; errors pass through redact() before they leave this module.

Adapters
  scripted            offline: returns recorded outputs (tests, replay, demo)
  anthropic           Anthropic Messages API (lowest-latency route; key from env)
  openai-compatible   OpenAI, Gemini (OpenAI-compatible endpoint), Ollama
  claude-code         the user's installed, unmodified `claude` CLI in print mode, all tools disabled
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import requests

from .. import common

ERROR_CODES = ("auth_missing", "rate_limited", "provider_unavailable", "timeout", "bad_output", "cap_exceeded")

_KEY_SHAPES = re.compile(
    r"(sk-ant-[A-Za-z0-9_\-]{8,}|sk-[A-Za-z0-9_\-]{16,}|AIza[0-9A-Za-z_\-]{20,}|xox[abpr]-[A-Za-z0-9\-]{10,}"
    r"|sk-CANARY[A-Za-z0-9_\-]*|AIzaCANARY[A-Za-z0-9_\-]*|xoxb-CANARY[A-Za-z0-9_\-]*)"
)
_SECRET_ENV = re.compile(r"(_KEY|_TOKEN|_SECRET|_PASSWORD)$")


def redact(text: Any) -> str:
    """Strip key-shaped strings and the value of any env var named *_KEY/*_TOKEN/*_SECRET/*_PASSWORD (NFR-S2;
    *_PASSWORD covers DOJI_SMTP_PASSWORD, CONTEXT §13)."""
    out = str(text)
    for name, value in os.environ.items():
        if _SECRET_ENV.search(name) and value and len(value) >= 8:
            out = out.replace(value, "[redacted]")
    return _KEY_SHAPES.sub("[redacted]", out)


class AdapterError(Exception):
    def __init__(self, code: str, detail: str, retry_after_s: float | None = None):
        assert code in ERROR_CODES, code
        super().__init__(f"{code}: {redact(detail)}")
        self.code = code
        self.detail = redact(detail)
        self.retry_after_s = retry_after_s


@dataclass
class Completion:
    text: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    latency_ms: int = 0


@dataclass
class AdapterStatus:
    id: str
    installed: bool
    signed_in: str            # yes | no | unknown | n/a
    key_present: bool | None
    version: str | None = None
    detail: str = ""


class ModelAdapter(Protocol):
    id: str
    kind: str

    def detect(self) -> AdapterStatus: ...
    def list_models(self) -> list[str]: ...
    def complete(self, *, run_id: str, role: str, system: str, user: str, max_output_tokens: int,
                 timeout_s: int, model: str) -> Completion: ...


def env_first(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return None


def _retry_after(headers: Any) -> float | None:
    raw = (headers or {}).get("retry-after") or (headers or {}).get("Retry-After")
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _http_error(response: requests.Response, provider: str) -> AdapterError:
    status = response.status_code
    if status in (401, 403):
        return AdapterError("auth_missing", f"{provider} refused the key (HTTP {status})")
    if status == 429:
        return AdapterError("rate_limited", f"{provider} rate limited the request", _retry_after(response.headers))
    if status in (408, 504):
        return AdapterError("timeout", f"{provider} timed out (HTTP {status})")
    if status == 529 or status >= 500:
        return AdapterError("provider_unavailable", f"{provider} is unavailable (HTTP {status})",
                            _retry_after(response.headers))
    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        message = str(error.get("message", ""))[:200]
    elif isinstance(error, str):                    # Ollama: {"error": "<message>"}
        message = error[:200]
    else:
        message = response.text[:200]
    return AdapterError("bad_output", f"{provider} rejected the request (HTTP {status}): {message}")


def _model_ids(response: requests.Response, provider: str) -> list[str]:
    """The ids in a {"data": [{"id": ...}, ...]} model list; any other shape is bad_output, never a crash."""
    try:
        data = response.json().get("data")
    except (ValueError, AttributeError):
        raise AdapterError("bad_output", f"{provider} returned a model list that is not a JSON object") from None
    if not isinstance(data, list):
        raise AdapterError("bad_output", f"{provider} returned a model list without a data array")
    if not all(isinstance(m, dict) for m in data):
        raise AdapterError("bad_output", f"{provider} returned a model list entry that is not an object")
    return [str(m["id"]) for m in data if m.get("id")]


# Kept module-level so tests can swap the transport without a network.
_post: Callable[..., requests.Response] = requests.post
_get: Callable[..., requests.Response] = requests.get
_SESSION = threading.local()


def _session() -> requests.Session:
    """One keep-alive session per thread: TLS is set up once, not on every call (latency)."""
    s = getattr(_SESSION, "s", None)
    if s is None:
        s = requests.Session()
        _SESSION.s = s
    return s


def _send(method: str, url: str, **kwargs: Any) -> requests.Response:
    fn = _post if method == "POST" else _get
    if fn in (requests.post, requests.get):
        return _session().request(method, url, **kwargs)
    return fn(url, **kwargs)


# --------------------------------------------------------------------------
# Scripted (offline)
# --------------------------------------------------------------------------

@dataclass
class ScriptedAdapter:
    """Replays outputs by (role, step) in order. A callable entry receives the prompt and returns text."""
    script: dict[str, list[Any]] = field(default_factory=dict)
    delay_s: float = 0.0
    id: str = "scripted"
    kind: str = "test"
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self):
        self._lock = threading.Lock()

    def detect(self) -> AdapterStatus:
        return AdapterStatus(self.id, True, "n/a", None, "1")

    def list_models(self) -> list[str]:
        return ["scripted"]

    def complete(self, *, run_id: str, role: str, system: str, user: str, max_output_tokens: int,
                 timeout_s: int, model: str) -> Completion:
        step = _step_hint(user)
        with self._lock:
            self.calls.append({"role": role, "step": step, "system": system, "user": user})
            queue = self.script.get(f"{role}:{step}") or self.script.get(role)
            if not queue:
                raise AdapterError("bad_output", f"script has no output for {role}:{step}")
            item = queue.pop(0) if len(queue) > 1 else queue[0]
        if self.delay_s:
            time.sleep(self.delay_s)
        if isinstance(item, Exception):
            raise item
        text = item(user) if callable(item) else str(item)
        return Completion(text=text, model="scripted", input_tokens=len(user) // 4,
                          output_tokens=len(text) // 4, cost_usd=None, latency_ms=int(self.delay_s * 1000))


def _step_hint(user: str) -> str:
    match = re.search(r"^STEP: (\w+)", user, re.MULTILINE)
    return match.group(1) if match else "unknown"


# --------------------------------------------------------------------------
# Anthropic Messages API
# --------------------------------------------------------------------------

class AnthropicAdapter:
    id = "anthropic"
    kind = "api"
    base = "https://api.anthropic.com/v1"
    version = "2023-06-01"
    KEY_ENV = ("DOJI_ANTHROPIC_API_KEY", "STOCKDESK_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY")

    def _key(self) -> str:
        key = env_first(*self.KEY_ENV)
        if not key:
            raise AdapterError("auth_missing", "set ANTHROPIC_API_KEY (or DOJI_ANTHROPIC_API_KEY) in your environment")
        return key

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._key(), "anthropic-version": self.version, "content-type": "application/json"}

    def detect(self) -> AdapterStatus:
        present = env_first(*self.KEY_ENV) is not None
        return AdapterStatus(self.id, True, "n/a", present, None,
                             "" if present else "no key in the environment")

    def list_models(self) -> list[str]:
        try:
            response = _send("GET", f"{self.base}/models?limit=100", headers=self._headers(), timeout=15)
        except requests.Timeout:
            raise AdapterError("timeout", "Anthropic did not list models within 15s") from None
        except requests.RequestException as exc:
            raise AdapterError("provider_unavailable", f"Anthropic: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise _http_error(response, "Anthropic")
        return _model_ids(response, "Anthropic")

    def complete(self, *, run_id: str, role: str, system: str, user: str, max_output_tokens: int,
                 timeout_s: int, model: str) -> Completion:
        body = {
            "model": model,
            "max_tokens": max_output_tokens,
            "system": [{"type": "text", "text": system}],
            "messages": [{"role": "user", "content": user}],
        }
        started = time.monotonic()
        try:
            response = _send("POST", f"{self.base}/messages", headers=self._headers(), json=body, timeout=timeout_s)
        except requests.Timeout:
            raise AdapterError("timeout", f"Anthropic did not answer within {timeout_s}s") from None
        except requests.RequestException as exc:
            raise AdapterError("provider_unavailable", f"Anthropic: {type(exc).__name__}") from None
        latency = int((time.monotonic() - started) * 1000)
        if response.status_code != 200:
            raise _http_error(response, "Anthropic")
        try:
            data = response.json()
            text = "".join(part.get("text", "") for part in data.get("content", []) if part.get("type") == "text")
            usage = data.get("usage") or {}
        except (ValueError, AttributeError):
            raise AdapterError("bad_output", "Anthropic returned a body that is not JSON") from None
        if data.get("stop_reason") == "max_tokens":
            raise AdapterError("bad_output", f"output hit the {max_output_tokens}-token cap before finishing")
        return Completion(text=text, model=data.get("model", model), input_tokens=usage.get("input_tokens"),
                          output_tokens=usage.get("output_tokens"), cost_usd=None, latency_ms=latency)


# --------------------------------------------------------------------------
# OpenAI-compatible (OpenAI, Gemini endpoint, Ollama)
# --------------------------------------------------------------------------

class OpenAICompatibleAdapter:
    id = "openai-compatible"
    kind = "api"
    KEY_ENV = ("DOJI_OPENAI_API_KEY", "STOCKDESK_OPENAI_API_KEY", "DOJI_GEMINI_API_KEY", "STOCKDESK_GEMINI_API_KEY",
               "OPENAI_API_KEY")
    BASE_ENV = ("DOJI_OPENAI_BASE_URL", "STOCKDESK_OPENAI_BASE_URL")
    DEFAULT_BASE = "https://api.openai.com/v1"

    def base(self) -> str:
        return (env_first(*self.BASE_ENV) or self.DEFAULT_BASE).rstrip("/")

    def _local(self) -> bool:
        return self.base().startswith(("http://localhost", "http://127.0.0.1"))

    def _headers(self) -> dict[str, str]:
        key = env_first(*self.KEY_ENV)
        if not key and not self._local():
            raise AdapterError("auth_missing", "set OPENAI_API_KEY (or DOJI_GEMINI_API_KEY with DOJI_OPENAI_BASE_URL)")
        headers = {"content-type": "application/json"}
        if key:
            headers["authorization"] = f"Bearer {key}"
        return headers

    def detect(self) -> AdapterStatus:
        present = env_first(*self.KEY_ENV) is not None
        return AdapterStatus(self.id, True, "n/a", present or self._local(), None, f"base {self.base()}")

    def list_models(self) -> list[str]:
        try:
            response = _send("GET", f"{self.base()}/models", headers=self._headers(), timeout=15)
        except requests.Timeout:
            raise AdapterError("timeout", "provider did not list models within 15s") from None
        except requests.RequestException as exc:
            raise AdapterError("provider_unavailable", f"{self.base()}: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise _http_error(response, "provider")
        return sorted(_model_ids(response, "provider"))

    def complete(self, *, run_id: str, role: str, system: str, user: str, max_output_tokens: int,
                 timeout_s: int, model: str) -> Completion:
        body = {"model": model, "max_tokens": max_output_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        started = time.monotonic()
        try:
            response = _send("POST", f"{self.base()}/chat/completions", headers=self._headers(), json=body,
                             timeout=timeout_s)
        except requests.Timeout:
            raise AdapterError("timeout", f"provider did not answer within {timeout_s}s") from None
        except requests.RequestException as exc:
            raise AdapterError("provider_unavailable", f"provider: {type(exc).__name__}") from None
        latency = int((time.monotonic() - started) * 1000)
        if response.status_code != 200:
            raise _http_error(response, "provider")
        try:
            data = response.json()
            choice = data["choices"][0]
            text = choice["message"].get("content") or ""
            usage = data.get("usage") or {}
        except (ValueError, KeyError, IndexError, TypeError):
            raise AdapterError("bad_output", "provider returned an unexpected body") from None
        if choice.get("finish_reason") == "length":
            raise AdapterError("bad_output", f"output hit the {max_output_tokens}-token cap before finishing")
        return Completion(text=text, model=data.get("model", model), input_tokens=usage.get("prompt_tokens"),
                          output_tokens=usage.get("completion_tokens"), cost_usd=None, latency_ms=latency)


# --------------------------------------------------------------------------
# Claude Code CLI (the user's own install and sign-in; we never touch its token)
# --------------------------------------------------------------------------

# Vars the subprocess may see. Other providers' keys are never passed through (NFR-S5), and ANTHROPIC_API_KEY only
# with the explicit opt-in below (DECISIONS A28): without it Claude Code uses the user's own Claude sign-in.
_CLI_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "SHELL", "TERM",
            "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME")
PASS_API_KEY_SETTING = "DOJI_CLAUDE_CODE_PASS_API_KEY"   # a yes/no setting (env or config.env), not a credential
API_KEY_WARNING = (f"{PASS_API_KEY_SETTING} is on: Claude Code receives ANTHROPIC_API_KEY and bills that key, "
                   "not your Claude sign-in")
_warned = threading.Event()


def pass_api_key() -> bool:
    return (common.env(PASS_API_KEY_SETTING) or "").strip().lower() in ("1", "true", "yes", "on")


def cli_env() -> dict[str, str]:
    env = {name: os.environ[name] for name in _CLI_ENV if name in os.environ}
    if pass_api_key() and os.environ.get("ANTHROPIC_API_KEY"):
        env["ANTHROPIC_API_KEY"] = os.environ["ANTHROPIC_API_KEY"]
    return env


def api_key_warning() -> str:
    """The billing warning when the opt-in is on and there is a key to pass, else ""."""
    return API_KEY_WARNING if pass_api_key() and os.environ.get("ANTHROPIC_API_KEY") else ""


class ClaudeCodeAdapter:
    """Flags from the Claude Code CLI reference (read 15 Dec 2026): -p, --output-format json, --tools "" (no
    built-in tools), --disallowedTools "*", --strict-mcp-config (no MCP servers), --no-session-persistence,
    --max-turns 1, --system-prompt (replaces the default prompt), --model. JSON field names
    (result, is_error, total_cost_usd, usage) are read defensively: UNVERIFIED until a live run."""
    id = "claude-code"
    kind = "cli"
    binary = "claude"
    _run: Callable[..., subprocess.CompletedProcess] = staticmethod(subprocess.run)

    def _path(self) -> str:
        path = shutil.which(self.binary)
        if not path:
            raise AdapterError("auth_missing", "Claude Code is not installed: install it, run `claude` once and sign in")
        return path

    def detect(self) -> AdapterStatus:
        path = shutil.which(self.binary)
        if not path:
            return AdapterStatus(self.id, False, "unknown", None, None, "claude not on PATH")
        try:
            out = self._run([path, "--version"], capture_output=True, text=True, timeout=10, env=cli_env())
            version = (out.stdout or "").strip() or None
        except (OSError, subprocess.SubprocessError):
            version = None
        detail = "sign-in is checked on the first call; run `claude` in a terminal to sign in"
        if api_key_warning():
            detail = f"{api_key_warning()}; {detail}"
        return AdapterStatus(self.id, True, "unknown", None, version, detail)

    def list_models(self) -> list[str]:
        return ["sonnet", "opus", "haiku"]  # Claude Code's own aliases (CLI reference); it resolves them

    def argv(self, system: str, model: str) -> list[str]:
        return [self._path(), "-p", "--output-format", "json", "--tools", "", "--disallowedTools", "*",
                "--strict-mcp-config", "--no-session-persistence", "--max-turns", "1",
                "--system-prompt", system, "--model", model]

    def complete(self, *, run_id: str, role: str, system: str, user: str, max_output_tokens: int,
                 timeout_s: int, model: str) -> Completion:
        if api_key_warning() and not _warned.is_set():
            _warned.set()
            common.log(f"warning: {api_key_warning()}")
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="doji-cc-") as cwd:   # empty working dir: nothing to read
            try:
                proc = self._run(self.argv(system, model), input=user, capture_output=True, text=True,
                                 timeout=timeout_s, cwd=cwd, env=cli_env())
            except subprocess.TimeoutExpired:
                raise AdapterError("timeout", f"Claude Code did not answer within {timeout_s}s") from None
            except OSError as exc:
                raise AdapterError("provider_unavailable", f"could not start Claude Code: {exc}") from None
        latency = int((time.monotonic() - started) * 1000)
        try:
            data = json.loads(proc.stdout or "{}")
        except ValueError:
            data = {}
        if not isinstance(data, dict):   # valid JSON but not the result object: treated like unreadable output
            data = {}
        text = data.get("result")
        if proc.returncode != 0 or data.get("is_error") or not isinstance(text, str):
            blob = redact((proc.stderr or "") + " " + str(data.get("result", "")))[:300].lower()
            if any(w in blob for w in ("log in", "login", "not authenticated", "invalid api key", "/login")):
                raise AdapterError("auth_missing", "Claude Code is not signed in: run `claude` in a terminal and sign in")
            if "rate" in blob and "limit" in blob:
                raise AdapterError("rate_limited", "Claude Code reported a usage limit")
            raise AdapterError("provider_unavailable", f"Claude Code failed (exit {proc.returncode}): {blob[:160]}")
        usage = data.get("usage") or {}
        cost = data.get("total_cost_usd")
        return Completion(text=text, model=model, input_tokens=usage.get("input_tokens"),
                          output_tokens=usage.get("output_tokens"),
                          cost_usd=float(cost) if isinstance(cost, (int, float)) else None, latency_ms=latency)


ADAPTERS: dict[str, Callable[[], Any]] = {
    "anthropic": AnthropicAdapter,
    "openai-compatible": OpenAICompatibleAdapter,
    "claude-code": ClaudeCodeAdapter,
}


def get(adapter_id: str) -> Any:
    if adapter_id not in ADAPTERS:
        raise AdapterError("auth_missing", f"unknown adapter {adapter_id!r}; choose one of {', '.join(ADAPTERS)}")
    return ADAPTERS[adapter_id]()
