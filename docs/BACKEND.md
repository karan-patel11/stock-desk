# DOJI backend notes

Written in full at B10. Until then this file keeps the list CLAUDE.md asks for: everything the build could not
confirm, marked **UNVERIFIED** here and in the code comments.

## UNVERIFIED

| Where | What is not confirmed | Phase |
|---|---|---|
| `deals.py` | Schedule 13D (as opposed to 13G) in a subject company's submissions: NKE has none to check against | B3 |
| `filings.py` | Section finding across filers other than NKE, AAPL and JPM: Item 1A needs a heading line of its own; the segment part needs a note-labelled heading (segment information, segment reporting, reportable segments, business segments) or one after a real Item 8 section, and ends at the next note or item or at the auditor's / management's internal-control report | B3 |
| `common.fetch_prices` | yfinance is not known to be thread-safe, so Yahoo calls are serialised behind one lock | B3 |
| `engine/confidence.py` | Rules where CONTEXT §7 is silent follow v1 (DECISIONS A13) | B2 |
| `adapters.py` | Gemini through the OpenAI-compatible endpoint | B0 |
| `adapters.py` | Claude Code `--output-format json` field names (`result`, `is_error`, `total_cost_usd`, `usage`) and the wording of its sign-in and usage-limit errors: read defensively, not seen live | B4 |
| `adapters.py` | Newer OpenAI models may refuse `max_tokens` and want `max_completion_tokens`; not changed without a live check | B4 |
| `adapters.py` | Anthropic `GET /v1/models?limit=100` read as one page (no `has_more` paging) | B4 |
| `connect.py` | Claude Code has no model-list command that DOJI uses: its models are the aliases sonnet, opus, haiku, and sign-in is "unknown" until the first call | B4 |

## Confirmed live (NKE, 15 Dec 2026)

- A subject company's submissions list Schedule 13G filings made by others (13 stake filings in five years).
- Post-December-2024 form names appear as `SCHEDULE 13G` and `SCHEDULE 13G/A`, next to older `SC 13G/A`.
- SEC older-filings pages use the `recent` column layout at the top level (NKE page 001: 2,001 filings, 1999–2015).
- 8-K acceptance times convert to New York correctly (16:16 EST → next session).
- After the fixes (second run): precedent 40 distinct events, 8 with a merged repeat 2.02 filing (A24); filings Item 1A
  starts at "ITEM 1A. RISK FACTORS" (97,519 characters, no page furniture at the end) and segments starts at
  "NOTE 15 — SEGMENT INFORMATION" (10,285 characters).

## Confirmed live (AAPL, JPM, 15 Dec 2026)

- After the fixes: AAPL Item 1A 86,657 characters, segments "Note 14 – Segment Information and Geographic Data"
  4,164 characters ending before the auditor's report; JPM Item 1A 112,855 characters, segments "Note 32 – Business
  segments & Corporate" 15,960 characters ending before Note 33. NKE unchanged.
- precedent: AAPL 40 distinct events (2017-05 to 2026-11), none merged; JPM (with `--etf XLF` by hand) 40 events,
  none merged. Merging (A24) only applies where repeats exist (NKE).
- `doji connect --offline` on Karan's Mac: Claude Code 2.1.345 detected through `claude --version` alone.

## B4 adapter defects fixed (tests written first, against the code as it stood)

- An error body of `{"error": "<message>"}` (Ollama), a JSON list or a string raised AttributeError; now bad_output.
- `list_models` on a non-JSON or wrongly shaped body crashed; now bad_output. Its timeout is now `timeout`.
- Claude Code stdout that is valid JSON but not an object raised AttributeError; now provider_unavailable.
- `redact()` also strips env values named `*_PASSWORD` (DOJI_SMTP_PASSWORD).

| `deals.py` | 13D/13G header layout (SUBJECT-COMPANY / FILED-BY) confirmed on JPM and XOM filings only | B4 |
| `config/cik_predecessors.json` | One link (XOM). Other successor issuers fail as "history under predecessor issuer" until a sourced link is added | B4 |

| `engine/controller.py`, `engine/prompts.py` | Never run against a real model: the gate uses the scripted adapter. Whether real models follow the JSON reply formats, and how often they need a repair, is unmeasured | B5 |
| `connectors.FETCH_BUDGET_S` | 20 s, proposed from one day of live timings (16 Dec) while GDELT answered 429 throughout | B5 |
| `engine/controller.py` | Cross-check "near" = 3 calendar days; lanes; advice-worded claims withheld (DECISIONS A32, ASSUMED) | B5 |

## B5 controller (16 Dec 2026)

- `engine/controller.py`: state machine, budget 8 + 5 + 1, human pool of 3, parallel round 1 and round-2 answers,
  repairs from a shared pool in a fixed order, cross-checks, redirects, commands, rate-limit pause, stale rule (A30),
  verdict, journal (`verdicts` table), resume from the log, byte-identical replay. Model replies are recorded,
  redacted, in `evidence/<run>/calls.jsonl` before their `model_call` event; `evidence/<run>/fetch.json` holds move's
  session window for cross-checks.
- `connectors.fetch_within` and the ledger seal (`common.ledger_tap` / `seal_tap`): the fetch budget (A31).
- `doji run TICKER --adapter ID --model NAME`, `--resume RUN`, `--replay RUN`.

## Decisions A25–A29 confirmed live (XOM, JPM, 15 Dec 2026)

- XOM precedent follows the predecessor link: 40 events, 38 under CIK 0000034088; XLE from SIC 2911. JPM: XLF from SIC 6021.
- JPM deals: 165 13D/13G headers read; 2 about JPM, 163 filed by JPMorgan about others (left out). 95 s on the first run.
- XOM filings reads the predecessor's 10-K; segment note found after adding the ASC 280 title.
- SEC pacing is now shared across data.sec.gov and www.sec.gov (it was per host).

## Measured (not claimed)

| What | Result | Where |
|---|---|---|
| Connector timings, 7 in parallel, AAPL JPM NKE MSFT XOM | warm ≤ 3.4 s per connector; cold ≤ 6.1 s except JPM precedent 23.9 s and deals 45.3 s; GDELT 429 on every news call (12–15 s) | scratch run, 16 Dec, not committed |
| Controller, scripted model, 20 offline runs | first event p50 0.7 ms, p95 1.4 ms; engine time per step p95 ≤ 21.5 ms (fetch, fake connectors), round 1 10.0 ms | scratch run, 16 Dec |
| SEC pacing, 30 requests from 6 threads | worst 1-second window 7 requests, smallest gap 150 ms | `tests/test_connectors.py` |
| Live NKE run: precedent, deals, filings | 3 SEC requests (later calls served from cache), worst 1-second window 2; precedent 1.8 s, filings 0.4 s | scratch run, not committed |
| Live XOM / JPM re-check after A25–A27 | 180 SEC requests (165 headers), worst 1-second window 6; JPM deals 95 s first run; XOM precedent 5.5 s | scratch run, not committed |
| Live AAPL / JPM / XOM, precedent, deals, filings | 66 SEC requests, worst 1-second window 7; AAPL precedent 2.0 s, JPM filings 1.6 s (a 10-K of 1.4 million characters of text) | scratch run, not committed |
| Live NKE re-run after the A24 and filings fixes | 1 SEC request (rest from cache), worst 1-second window 1; precedent 1.8 s, deals 0.1 s, filings 0.2 s | scratch run, not committed |
| Event log streaming, in process | p50 ≈ 0.2 ms, p95 ≈ 0.5 ms | `tests/test_engine_events.py` |
| Event log streaming, across processes | p50 ≈ 28 ms, p95 ≈ 53 ms | `tests/test_engine_events.py` |
