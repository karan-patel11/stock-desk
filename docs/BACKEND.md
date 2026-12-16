# DOJI backend notes

Written in full at B10. Until then this file keeps the list CLAUDE.md asks for: everything the build could not
confirm, marked **UNVERIFIED** here and in the code comments.

## UNVERIFIED

| Where | What is not confirmed | Phase |
|---|---|---|
| `deals.py` | The subject company's submissions JSON lists Schedule 13D/13G filed by others (EDGAR's company page shows them) | B3 |
| `deals.py` | Form names after EDGAR's December 2024 switch to structured 13D/13G filings: `SC 13D` and `SCHEDULE 13D` spellings both accepted | B3 |
| `filings.py` | Finding Item 1A and the segment note by headings works across real filers (tested on synthetic 10-K HTML only) | B3 |
| `common.fetch_prices` | yfinance is not known to be thread-safe, so Yahoo calls are serialised behind one lock | B3 |
| `move._filings` | SEC older-filings pages (`filings.files`) hold the same column layout as `recent`, at the top level of each page (per SEC's API documentation; tested on synthetic pages only) | B3 |
| `engine/confidence.py` | Rules where CONTEXT §7 is silent follow v1 (DECISIONS A13) | B2 |
| `adapters.py` | Gemini through the OpenAI-compatible endpoint | B0 |

## Measured (not claimed)

| What | Result | Where |
|---|---|---|
| SEC pacing, 30 requests from 6 threads | worst 1-second window 7 requests, smallest gap 150 ms | `tests/test_connectors.py` |
| Event log streaming, in process | p50 ≈ 0.2 ms, p95 ≈ 0.5 ms | `tests/test_engine_events.py` |
| Event log streaming, across processes | p50 ≈ 28 ms, p95 ≈ 53 ms | `tests/test_engine_events.py` |
