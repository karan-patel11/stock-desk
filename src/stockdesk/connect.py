"""doji connect: which AI accounts this machine can use (BUILD_PLAN B4).

  doji connect [--adapter ID] [--offline] [--json]

For each adapter (anthropic, openai-compatible, claude-code) it reports: installed, signed in, key present, and the
models the provider lists. Nothing is written anywhere: keys stay in the environment (CLAUDE.md rule 4), and every
error has already passed through adapters.redact().

Which requests it makes (CLAUDE.md rule 10: only the providers the user chose):
- anthropic / openai-compatible: GET <base>/models, only when that adapter's key is in the environment (or the
  openai-compatible base is a local Ollama). No key, no request.
- claude-code: `claude --version` only. When DOJI_CLAUDE_CODE_PASS_API_KEY is on (DECISIONS A28) it warns that
  Claude Code will bill ANTHROPIC_API_KEY. The CLI has no model-list command, so its models are its own aliases
  (UNVERIFIED: no list from the CLI); sign-in is "unknown" until the first real call, because checking it would
  spend the user's usage.
--offline makes no request and starts no process except `claude --version`.

Exit 0 when at least one adapter is ready (models listed, or Claude Code installed), 1 otherwise or on bad input.
--json prints {"ok": ..., "adapters": [...]}, each entry shaped like DESK_API /api/status adapters plus detail.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Sequence

from .engine import adapters

ORDER = ("anthropic", "openai-compatible", "claude-code")


@dataclass
class Report:
    id: str
    installed: bool
    signed_in: str                 # yes | no | unknown | n/a
    key_present: bool | None
    models_ok: bool | None         # None: not checked (offline, no key, or no list to fetch)
    models: list[str] = field(default_factory=list)
    models_source: str = ""        # provider | aliases | ""
    version: str | None = None
    detail: str = ""
    warning: str = ""
    ms: float = 0.0


def check(adapter_id: str, offline: bool) -> Report:
    adapter = adapters.get(adapter_id)
    t0 = time.perf_counter()
    status = adapter.detect()
    report = Report(adapter_id, status.installed, status.signed_in, status.key_present, None,
                    version=status.version, detail=adapters.redact(status.detail))
    if adapter_id == "claude-code":
        report.warning = adapters.api_key_warning()
        if status.installed:
            report.models, report.models_source = adapter.list_models(), "aliases"
    elif offline:
        report.detail = (report.detail + "; " if report.detail else "") + "models not listed (--offline)"
    elif status.key_present:
        try:
            report.models = adapter.list_models()
            report.models_ok, report.models_source = bool(report.models), "provider"
            if not report.models:
                report.detail = (report.detail + "; " if report.detail else "") + "the provider listed no models"
        except adapters.AdapterError as exc:
            report.models_ok = False
            report.detail = (report.detail + "; " if report.detail else "") + str(exc)
    report.ms = round((time.perf_counter() - t0) * 1000, 1)
    return report


def ready(report: Report) -> bool:
    return report.models_ok is True or (report.id == "claude-code" and report.installed)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="doji connect", description="Check which AI accounts DOJI can use.")
    parser.add_argument("--adapter", choices=ORDER, help="check only this adapter")
    parser.add_argument("--offline", action="store_true", help="do not ask any provider for its models")
    parser.add_argument("--json", action="store_true", help="print one JSON object instead of text")
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return 0 if exc.code == 0 else 1
    reports = [check(a, args.offline) for a in ([args.adapter] if args.adapter else ORDER)]
    ok = any(ready(r) for r in reports)
    if args.json:
        print(adapters.redact(json.dumps({"ok": ok, "adapters": [asdict(r) for r in reports]})))
        return 0 if ok else 1
    width = max(len(r.id) for r in reports)
    for r in reports:
        state = "READY" if ready(r) else "NO"
        if r.id == "claude-code":
            facts = f"installed {'yes' if r.installed else 'no'}, sign-in {r.signed_in}"
            if r.version:
                facts += f", {r.version}"
        else:
            facts = f"key {'present' if r.key_present else 'missing'}"
        if r.models:
            shown = ", ".join(r.models[:8]) + (f" (+{len(r.models) - 8} more)" if len(r.models) > 8 else "")
            facts += f"; models ({r.models_source}): {shown}"
        print(adapters.redact(f"{state:<5}  {r.id:<{width}}  {facts}  [{r.ms:.0f} ms]"))
        if r.detail and (not ready(r) or r.models_ok is False):
            print(adapters.redact(f"{'':<5}  {'':<{width}}  {r.detail}"))
        if r.warning:
            print(adapters.redact(f"{'':<5}  {'':<{width}}  WARNING: {r.warning}"))
    print("At least one AI account is ready." if ok else
          "No AI account is ready: set ANTHROPIC_API_KEY or OPENAI_API_KEY in your environment, or install and sign "
          "in to Claude Code. Keys are read from the environment only; DOJI never stores them.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
