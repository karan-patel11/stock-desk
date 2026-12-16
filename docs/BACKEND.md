# DOJI backend notes

Written in full at B10. Until then this file keeps the list CLAUDE.md asks for: everything the build could not
confirm, marked **UNVERIFIED** here and in the code comments.

## UNVERIFIED

| Where | What is not confirmed | Phase |
|---|---|---|
| `deals.py` | Schedule 13D (as opposed to 13G) in a subject company's submissions: NKE has none to check against | B3 |
| `filings.py` | Section finding across filers other than NKE: Item 1A needs a heading line of its own; the segment part needs a note-labelled heading or a heading after a real Item 8 section. Fixed and confirmed on NKE only | B3 |
| `common.fetch_prices` | yfinance is not known to be thread-safe, so Yahoo calls are serialised behind one lock | B3 |
| `engine/confidence.py` | Rules where CONTEXT §7 is silent follow v1 (DECISIONS A13) | B2 |
| `adapters.py` | Gemini through the OpenAI-compatible endpoint | B0 |

## Confirmed live (NKE, 15 Dec 2026)

- A subject company's submissions list Schedule 13G filings made by others (13 stake filings in five years).
- Post-December-2024 form names appear as `SCHEDULE 13G` and `SCHEDULE 13G/A`, next to older `SC 13G/A`.
- SEC older-filings pages use the `recent` column layout at the top level (NKE page 001: 2,001 filings, 1999–2015).
- 8-K acceptance times convert to New York correctly (16:16 EST → next session).
- After the fixes (second run): precedent 40 distinct events, 8 with a merged repeat 2.02 filing (A24); filings Item 1A
  starts at "ITEM 1A. RISK FACTORS" (97,519 characters, no page furniture at the end) and segments starts at
  "NOTE 15 — SEGMENT INFORMATION" (10,285 characters).

## Measured (not claimed)

| What | Result | Where |
|---|---|---|
| SEC pacing, 30 requests from 6 threads | worst 1-second window 7 requests, smallest gap 150 ms | `tests/test_connectors.py` |
| Live NKE run: precedent, deals, filings | 3 SEC requests (later calls served from cache), worst 1-second window 2; precedent 1.8 s, filings 0.4 s | scratch run, not committed |
| Live NKE re-run after the A24 and filings fixes | 1 SEC request (rest from cache), worst 1-second window 1; precedent 1.8 s, deals 0.1 s, filings 0.2 s | scratch run, not committed |
| Event log streaming, in process | p50 ≈ 0.2 ms, p95 ≈ 0.5 ms | `tests/test_engine_events.py` |
| Event log streaming, across processes | p50 ≈ 28 ms, p95 ≈ 53 ms | `tests/test_engine_events.py` |
