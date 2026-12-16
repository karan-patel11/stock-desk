# Roundtable event contract (run events)

Roundtable and the CLI render a run **only** from these events. Change this file, `engine/events.py` and the page's validator (`web/protocol.js`, rewritten in F3 to match this file; see DECISIONS.md) together, in one commit.

## Envelope
```json
{"seq": 12, "run_id": "r-20261215-01", "ts": "2026-12-15T15:02:11Z", "type": "report", "actor": "technical", "payload": {}}
```
- `seq` strictly increases per run. Clients drop `seq <= last seen`, so reconnecting with `?after=<seq>` is safe.
- `actor`: `controller | user | chief | fundamental | technical | news` (`sentiment` is accepted as an alias of `news`).
- Character mapping: chief = Yoko · fundamental = Theo · technical = Iris · news = Remy · `verification` events (controller) = **Jev**.
- Limits: strings ≤ 2,000 characters; payload ≤ 20 kB. The server refuses to write anything outside the contract, and the page stops on anything unknown (fail closed). **Payloads are strict (DECISIONS A17): a payload, and every nested object the table spells out, may carry only the keys listed here (required → optional). Any other key is refused on write and stops the page.**
- Optional on any payload: `ms` (step or call duration, for latency display).

## The 14 types

| type | actor | payload (required → optional) |
|---|---|---|
| `run_started` | controller | `ticker, goal, caps{calls:14, core:8, repair:5, verdict_retry:1, rounds:2, human:3}` → `as_of, adapter, model` |
| `fetch_done` | controller | `connector, status(ok\|no_data\|failed\|partial), entries[{id, fact, value, unit, period, source, source_tier, locator, url, derived_from, available_at}]` → `detail` (exactly these entry keys: the ledger's `run`, `tool` and `retrieved_at` are left out). Split into several events when a payload would exceed 20 kB |
| `model_call` | a role | `step(round1\|repair\|round2\|verdict\|human), bundle[E ids], purpose` → `ms, tokens_in, tokens_out` (sent when the call ends, as a second event with the same `step`) |
| `report` | analyst | `text, stance{short, medium, long}` → `claims[{type: fact\|event\|analysis, text, value, unit, family, period, cite}]` |
| `verification` | controller (Jev) | `role, round(1\|2\|human), results[{cite, claim, status: PASS\|FAIL, reason}]` (a FAIL reason starts with a failure code, below; results may also carry `code`) → `crosschecks[{news_cite, filing: found\|none, move: {z, label}, note}]`, `unsupported_shift: bool` |
| `question` | chief | `target, question, cites[E ids]` |
| `answer` | analyst or chief | `text, cites` → `corrects(E id)`, `redirect(role)`, `stance` |
| `interjection` | user | `kind(question\|command), text` → `target, command(pause\|resume\|verdict_now\|kill), routed_to(role), note(bool), user_evidence[E ids]` |
| `paused` / `resumed` | controller | `reason(user\|rate_limited)` → `retry_after_s` |
| `cap_hit` | controller | `cap(calls\|repair\|rounds\|human\|tokens), value` |
| `verdict` | chief | `headline, horizons{short\|medium\|long: {direction, confidence, why}}, proofs[3 E ids], flips[{kind: metric_threshold\|indicator_state\|event\|narrative, text, ref}], disagreement, citations{verified, total, corrected}, advice_scan{checked: bool, matches[]}, disclaimer` → `not_enough_evidence: bool` |
| `run_failed` | controller | `error` (typed) → `detail` |
| `run_finished` | controller | `calls, tokens_in, tokens_out, cost_usd` (nulls allowed) → `ms_total, ms_by_step{}` |

Rules:
- `fetch_done` status `partial` (Karan, 16 Dec): the connector was still running when the fetch budget ended. Its
  entries are those it had written by then; `detail` says so. It keeps running in the background to fill the cache,
  but nothing it writes afterwards reaches the run, and the run never waits for it.
- A FAIL `reason` for evidence that cannot back a fact names why: `wrong_fact: unrated source: E7 (news.py) can back an event claim only` (DECISIONS A16).
- `confidence` values come from code only: `low | medium | high`, or `null` when `not_enough_evidence`.
- `[E12]` inside any text renders as a clickable evidence chip.
- Every verdict carries `disclaimer` containing "Research only, not financial advice." (required; a verdict without it is refused).
- `advice_scan` is `{checked: bool, matches: [phrase]}`: whether code scanned the verdict's user-facing text, and the advice phrases found. A verdict is written only with `checked: true` and `matches: []`; anything else is refused (fail closed).
- **Failure codes** (CONTEXT §6), the only ones a FAIL result may carry, as `"<code>: <detail>"` in `reason` and, when present, in `code`:
  `off_small` (value within 10% of the stored one) · `off_large` · `unit_swap` · `wrong_fact` · `wrong_period` · `missing_id` · `uncited` · `advice`.
- No other types. **Open:** `report_delta` (token streaming) may be added in phase F3, only with owner approval.

## Endpoints (local server, 127.0.0.1)
- `POST /api/runs {ticker, goal}` → `{run_id}`. `run_started` is written before the response.
- `GET /api/runs/{id}/events?after={seq}` → `application/x-ndjson`, one event per line, held open until `run_finished` or `run_failed`. A keep-alive blank line every 15 s.
- `POST /api/runs/{id}/commands {command: pause|resume|verdict_now|kill|ask, text?, target?}` → `202`. The result arrives as events.
- `GET /api/runs?limit=` → recent runs; `GET /api/runs/{id}/evidence` → the full ledger with verification results.
- Auth on every call: header `X-Stockdesk-Token` (from `<meta name="stockdesk-token">`), plus Host and Origin checks. Wrong token, Host or Origin → `403`.

## Server rules (the page does not enforce these)
- `verdict_now` only after the first verification. Before that it is queued and noted.
- Human questions use their own pool of 3, separate from the 14-call budget.
- User-typed numbers become `user_supplied` evidence: discussable, never a proof.
- Advice scan on everything user-facing.
