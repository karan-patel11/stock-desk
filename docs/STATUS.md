# DOJI build status

Updated 15 Dec 2026, at the end of a build session. Read this right after `CLAUDE.md`. Keep it current: rewrite it
at the end of every session.

## Where the build is

| | |
|---|---|
| Branch | `doji/main` (pushed to `origin/doji/main` up to `10f88c0`; later commits are local until Karan approves a push) |
| Phases done | **B0** branch, docs, engine draft, `doji` alias · **B1** event log and run store · **B2** trust layer v2 · **B3** connectors |
| Current phase | **B4 · Adapters, connect, doctor** (not started) |
| Tests | **711 passed**, offline, `python -m pytest -q` (about 20 s) |
| Last code commit | `454ac00` SEC older-filings pages: connectors read past the recent block when their window needs it |

Phase gates, as measured:
- **B1:** in-process streaming p50 ≈ 0.2 ms, p95 ≈ 0.5 ms (gate < 50 ms); across processes p50 ≈ 28 ms, p95 ≈ 53 ms.
- **B2:** fault injection 139/139 typed fact faults caught across 12 fault types, plus event, analysis, prose and 17/17
  verdict faults; 0 false alarms on clean fixtures; confidence identical on 4,320 input combinations scored twice.
- **B3:** fixtures for each of the 7 connectors, typed errors as `fetch_done` statuses, a second run makes no request
  (cache), SEC pacing measured at a worst 7 requests in any second (30 requests from 6 threads, 150 ms apart).

## What exists (engine)

- `engine/events.py`: the 14 event types of `docs/contracts/EVENTS.md`, strict keys (A17), SQLite WAL store with the
  six store tables, `follow()` streaming, `purge`.
- `engine/trust.py`: typed claims (fact, event, analysis), the 8 failure codes, look-ahead guard (`late`, `usable`),
  tier rules (only T1–T4 back facts and proofs; unrated and company_statement back events only), chief questions,
  structured verdicts, `verdict_payload`, `unsupported_shift`.
- `engine/confidence.py`: confidence v2 (CONTEXT §7 plus A13), deterministic.
- `engine/connectors.py`: fund, tech, news, move, precedent (`--from-8k`), deals, filings run in parallel, chunked
  `fetch_done`. SEC older-filings pages read when a window needs them (A22).
- `engine/adapters.py`: scripted, anthropic, openai-compatible, claude-code adapters **from the engine draft patch,
  with no tests of their own yet**. This is B4's starting point.

## Open decisions (owner)

1. **Publisher tiers:** `src/stockdesk/data/config/publisher_tiers.json` holds a proposed domain list (Reuters, AP,
   Bloomberg … T3; Yahoo Finance, MSN … T4; press wires = company_statement). It applies only once `approved_by` is
   filled. Until then every headline is unrated.
2. **Narrator token vs rule 4:** `scripts/narrator.py` reads `SLACK_BOT_TOKEN` from `<home>/config.env`, a file;
   CLAUDE.md rule 4 says no credential is ever stored in a file. Not changed yet.
3. From `docs/DECISIONS.md` "Open": `report_delta` streaming (decide at F3), desktop shell (A10), hedging and
   trading-style profiles, which factor feed first, Anthropic confirmation on launching the user's Claude Code,
   SEBI/US registration before any public launch, the logo kit.
4. Housekeeping for Karan: local `main` is behind `origin/main`; `docs/site/index.before-pitch.html` is untracked and
   untouched; the old news-gate checkout still holds the tags_8k pre-approval YAML; old commits with personal paths may
   remain unreachable on GitHub.

## UNVERIFIED (also in `docs/BACKEND.md` and code comments)

- `deals.py`: the subject company's submissions JSON lists Schedule 13D/13G filed by others.
- `deals.py`: 13D/13G form names after EDGAR's December 2024 change (`SC 13D` and `SCHEDULE 13D` both accepted).
- `move._filings`: older-filings pages use the same column layout as `recent`, at the top level of each page
  (tested on synthetic pages only).
- `filings.py`: finding Item 1A and the segment note by headings works on real filers (synthetic 10-K only).
- `common.fetch_prices`: yfinance thread safety; Yahoo calls are serialised behind one lock.
- `engine/confidence.py`: rules where CONTEXT §7 is silent follow v1 (A13).
- `engine/adapters.py`: Claude Code CLI flags and JSON field names until a live run; Gemini through the
  OpenAI-compatible endpoint.
- No connector has been run against the live services in this phase. The opt-in live check is still
  `scripts/smoke_live.sh`.

## What the next session does first

1. Read `CLAUDE.md`, this file, then `docs/BUILD_PLAN.md` § B4 and `docs/CONTEXT.md` § on adapters (the provider
   table and the provider-terms rules).
2. Run `python -m pytest -q` and confirm **711 passed** before changing anything.
3. Start **B4** with tests for `engine/adapters.py` as it stands, before changing it:
   - mocked-transport tests for `AnthropicAdapter` and `OpenAICompatibleAdapter` (success, 401, 429 with
     Retry-After, 5xx, timeout, malformed body → the adapter error codes);
   - `ClaudeCodeAdapter`: the subprocess env is exactly `cli_env()` (no other provider's key) and its working
     directory is an empty temporary folder (check the code: if it is not, fix it);
   - redaction: key-shaped strings and `*_KEY/*_TOKEN/*_SECRET` values never appear in errors.
4. Then build `doji connect` (detect each adapter; list models from the provider, never a hard-coded list) and add
   the leak scan to `doji doctor`.
5. B4 gate: mocked transport tests, Claude Code env and cwd tests, redaction tests. Report the test count, then stop
   for Karan's go-ahead. Ask before every push, after the key/token/email/path scan.
