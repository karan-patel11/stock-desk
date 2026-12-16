# DOJI build plan

Work one phase at a time. **A phase ends only when its gate passes.** At every gate, report: tests passed (count), what was measured, and what is UNVERIFIED. Then stop for Karan's go-ahead before starting the next phase.

Backend first (B0–B10), then frontend (F1–F5), then packaging (P1). India and Slack come later.

---

## B0 · Consolidate
1. Copy this doc set into the repo (`CLAUDE.md` at the root, the rest under `docs/`).
2. Push the local branches: `feat/news-gate` (`move.py`, 384 tests) and the Roundtable frontend (`web/spaces*`). Merge everything into `doji/main`. Never drop tests.
3. Apply `doji-engine-draft.patch` (`git am`). Keep `engine/events.py` and `engine/adapters.py`. **Rework `engine/trust.py`** to typed claims (A4); its text-matching fact binding becomes a fallback for prose only.
4. Add the `doji` console script as an alias of `stockdesk`.

**Gate:** offline suite green; count reported; `doji --help` works.

## B1 · Event log and run store
- Finish `engine/events.py` to match `docs/contracts/EVENTS.md` (14 types, new optional fields).
- Add tables: alerts, theories, graph_nodes, graph_links, exposures, scorecard.

**Gate:** tests for validation, ordering, concurrent writers, closed runs, reopening after a kill, and no missed wake-ups (a streaming latency test under 50 ms on local disk).

## B2 · Trust layer v2
- `available_at` on evidence; look-ahead rejection.
- Typed claims schema; the verifier binds value + family + period; undeclared numbers fail.
- Typed failure reasons (off_small, off_large, unit_swap, wrong_fact, wrong_period, missing_id, uncited, advice).
- Confidence v2 (CONTEXT §7). Stance parser. Chief question and verdict validation (structured flips).
- `user_supplied` evidence.

**Gate:** the fault-injection suite detects 100% of injected faults with 0 false alarms on the clean fixtures; confidence is deterministic (same inputs, same output).

## B3 · Connectors
- Wrap fund, tech, news and move as in-process connectors. They run in parallel within their rate limits and emit chunked `fetch_done` events.
- Precedent from 8-K item 2.02 (UTC → New York, 16:00 cutoff), windows 5, 30, 90 and 250.
- Deals and stakes: 13D/13G and 8-K 1.01/2.01.
- Filing text: 10-K Item 1A and segments, stored for exposure tagging.
- Reuse the `tags_8k` logic; never duplicate it.

**Gate:** fixture tests per connector; typed errors; a cache-hit test; the SEC rate stays under 10 requests per second (paced test).

## B4 · Adapters, connect, doctor
- Scripted, anthropic, openai-compatible and claude-code adapters.
- `doji connect` detects each one; models are listed from the provider.
- `doji doctor` includes the leak scan.

**Gate:** mocked transport tests; the Claude Code subprocess env holds no other provider's key and its cwd is empty; redaction tests.

## B5 · Controller (the run)
- State machine, budget 8 + 5 + 1, human pool of 3.
- Parallel round 1, repairs and round-2 answers.
- Cross-checks, redirects, commands, rate-limit pause.
- Stale-data rule; verdict; journal; resume after restart; replay.

**Gate:**
- A full scripted run produces the expected card.
- Kill-and-resume gives the same card.
- Replay is byte-identical.
- Cap tests pass.
- The planted-instruction suite and the trap suite pass.

## B6 · Portfolio, settings, search, layout
- `portfolio.json` with CSV import, arithmetic (weights, drift, sectors, net beta, leverage), the search index, layout storage with an overlap check, and schedules and digest settings files.
- The config loader rejects credential-shaped keys.

**Gate:** unit tests; search p95 under 50 ms on a 10k-entry index.

## B7 · Watch engine (autorun)
- In-process scheduler with user ticks and catch-up after sleep.
- Code-only watch checks, material-change rules, alerts, and a full-review trigger with the daily cap.

**Gate:** a simulated clock test over 30 days with fixtures; 0 AI calls in watch-only ticks; the cap holds.

## B8 · Graph, exposures, theories
- Build the graph on add or refresh; enforce 2 hops.
- Exposure tagging with exact-quote checks (factors file v1).
- Theory creation from triggers; watch lists; scoring; scorecard. Follow `docs/SCENARIOS_AND_THEORIES.md`.

**Gate:** the fertilizer example passes as a fixture end to end; a tag with a missing quote is rejected; theories never reach a verdict as facts.

## B9 · Digest
- Daily digest builder; desktop notification hook; optional SMTP from env vars only (nothing written).

**Gate:** the canary scan stays at 0 hits with SMTP vars set; "email not configured" appears when the vars are missing.

## B10 · Server and backend acceptance
- All endpoints in both contracts.
- 127.0.0.1, token, Host and Origin checks, CSP; NDJSON streams; static `web/`.

**Gate (backend done):**
- 403 tests, canary 0 hits, offline suite green.
- **One live NKE run** on Karan's Mac with its event log and timings committed under `docs/runs/`.
- **Latency report:** p50/p95 per step over 15 runs per adapter (Anthropic API vs Claude Code).
- `docs/BACKEND.md` written.

---

## F1 · Shell
- Shared app shell: brand (DOJI kit colors and seal), top-level navigation Desk ⇄ Roundtable, the search bar, the token handshake, and status.

## F2 · Desk
- Fixed-grid customizable layout (drag, move, resize, hide, presets).
- All panels from `DESK_API.md`; sector distribution; alerts live stream.
- **Budget:** interactive in under 2 s; 60 fps while dragging.

## F3 · Roundtable 3D
- Three.js (vendored, pinned) room with the crew as 2D cutouts, lighting, camera drift and a speaker spotlight.
- Glass panels for the run rail, log, evidence, question box and meters.
- **Budget:** first frame in under 3 s, 60 fps; reduced-motion mode.
- Decide `report_delta` here (owner approval).

## F4 · Settings UI
- Portfolio settings, CSV import, schedules, alerts, digest.
- The digest view. The "What you get from DOJI" onboarding (CONTEXT §1).

## F5 · Polish
- Transitions Desk ⇄ Roundtable, accessibility (contrast, keyboard), the empty and error states ("no data", "unexplained", "rate limited", "not signed in").
- Browser checks.

## P1 · Desktop app
- Shell choice (A10).
- Bundled Python engine; menu-bar icon (tray assets from the logo kit); native notifications.
- Icons; clean-install test on a fresh Mac; first verdict in under 15 minutes.

## Later
India pack · Slack (v1.1) · MCP server (v1.2) · hedging and style profiles · optional factor feeds · peer-propagation test (decides whether links may ever claim impact).
