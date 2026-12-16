# DOJI build status

Updated 15 Dec 2026, at the end of a build session. Read this right after `CLAUDE.md`. Keep it current: rewrite it
at the end of every session.

## Where the build is

| | |
|---|---|
| Branch | `doji/main` (pushed to `origin/doji/main` up to `e79683e`; later commits are local until Karan approves a push) |
| Phases done | **B0** branch, docs, engine draft, `doji` alias · **B1** event log and run store · **B2** trust layer v2 · **B3** connectors |
| Current phase | B3 fixes from the live NKE run are done and confirmed live. **Next: B4 · Adapters, connect, doctor, once Karan says go** |
| Tests | **735 passed**, offline, `python -m pytest -q` (about 20 s) |
| Last code commit | precedent A24 merge and filings section fixes (see `git log`) |

Phase gates, as measured:
- **B1:** in-process streaming p50 ≈ 0.2 ms, p95 ≈ 0.5 ms (gate < 50 ms); across processes p50 ≈ 28 ms, p95 ≈ 53 ms.
- **B2:** fault injection 139/139 typed fact faults caught across 12 fault types, plus event, analysis, prose and 17/17
  verdict faults; 0 false alarms on clean fixtures; confidence identical on 4,320 input combinations scored twice.
- **B3:** fixtures for each of the 7 connectors, typed errors as `fetch_done` statuses, a second run makes no request
  (cache), SEC pacing measured at a worst 7 requests in any second (30 requests from 6 threads, 150 ms apart);
  SEC older-filings pages read when a window needs them.

## Live SEC check, NKE (15 Dec, scratch home, nothing committed)

First run matched the synthetic tests on: 16:00 New York cutoff (accepted 16:16 EST → next session), T1 event dates
with `available_at` = SEC acceptance, T2 excess returns; deals found 13 stake filings (`SC 13G/A`, `SCHEDULE 13G`,
`SCHEDULE 13G/A`) and 5 deal 8-Ks in five years; the older-filings page layout (NKE page 001, 2,001 filings) parses;
pacing stayed at or under 2 SEC requests a second.

It found three breaks, now fixed with tests built from synthetic copies of NKE's layouts and confirmed by a second
live run:

| Break | Fix | Second live run |
|---|---|---|
| precedent counted a second item-2.02 8-K, filed 2 to 7 days later, as a new event | A24: within 10 sessions of the previous one is the same event; earliest filing kept, merged accessions in the evidence; 40 distinct events, reading back to 16 years once if needed | 40 distinct events (2016-12 to 2026-10), 8 with a merged repeat; n = 40/40/39/36 |
| filings Item 1A started at a cross-reference line in Item 1 and ended with page furniture | a start must be a line holding only the heading; ends are heading lines; trailing "Table of Contents" / "FORM 10-K nn" lines trimmed | starts "ITEM 1A. RISK FACTORS", 97,519 characters |
| filings segments was MD&A's "SEGMENT INFORMATION / See Note 15" pointer | note-labelled heading preferred, else a heading after the real Item 8 section; never one before Item 8 | starts "NOTE 15 — SEGMENT INFORMATION", 10,285 characters |

Also fixed in passing: a filing older than the price history was placed on the first session in the data; it is now
skipped with a warning.

## Slack narrator (rule 4 exception, A23)

- No file held a Slack token, and none was ever committed (both repositories: all refs, reflogs and unreachable
  commits). The only match is the test placeholder `xoxb-test-not-a-real-token`.
- `scripts/narrator.py` reads `SLACK_BOT_TOKEN` from the environment only; `scripts/slack-up.sh` reads the Keychain
  item `doji-slack` and passes it to the narrator process alone. A token in config.env is ignored with a warning.
- **Waiting on Karan:** create the Keychain item (`security add-generic-password -s doji-slack -a "$USER" -w`),
  post a 🔊 line in the desk channel, and run `scripts/slack-up.sh --once --dry-run` to see it printed. The narrator
  is read-only by design (it never posts), so this is the end-to-end test. Nothing needs removing from config.env.
- `doji doctor` now fails on any credential-shaped value in DOJI files (file, line and kind; never the value).

## Open decisions (owner)

1. **Publisher tiers:** `src/stockdesk/data/config/publisher_tiers.json` holds a proposed domain list; it applies only
   once `approved_by` is filled. Until then every headline is unrated.
2. From `docs/DECISIONS.md` "Open": `report_delta` streaming (decide at F3), desktop shell (A10), hedging and
   trading-style profiles, which factor feed first, Anthropic confirmation on launching the user's Claude Code,
   SEBI/US registration before any public launch, the logo kit.
3. Housekeeping for Karan: local `main` is behind `origin/main`; `docs/site/index.before-pitch.html` is untracked and
   untouched; the old news-gate checkout still holds the tags_8k pre-approval YAML; old commits with personal paths may
   remain unreachable on GitHub.

## UNVERIFIED (also in `docs/BACKEND.md` and code comments)

- `deals.py`: Schedule 13D (not 13G) in a subject company's submissions; NKE has none.
- `filings.py`: section finding is fixed and confirmed on NKE only; other filers' 10-K layouts are untested.
- `common.fetch_prices`: yfinance thread safety; Yahoo calls are serialised behind one lock.
- `engine/confidence.py`: rules where CONTEXT §7 is silent follow v1 (A13).
- `engine/adapters.py`: Claude Code CLI flags and JSON field names until a live run; Gemini through the
  OpenAI-compatible endpoint.
- Live-checked so far: precedent, deals and filings on NKE only. fund, tech, news and move have not been run live in
  the engine; the opt-in live check is `scripts/smoke_live.sh`.

## What the next session does first

1. Read `CLAUDE.md`, this file, then `docs/BUILD_PLAN.md` § B4.
2. Run `python -m pytest -q` and confirm **735 passed** before changing anything.
3. Wait for Karan's go-ahead on B4. Then: tests for `engine/adapters.py` as it stands (mocked transport, Claude Code
   env and empty cwd, redaction), then `doji connect`; the doctor leak scan is already in.
4. Worth one more live check when convenient: `filings` on two or three other large filers (different 10-K layouts),
   in a scratch home, nothing committed.
5. Report the test count at each gate, stop for Karan's go-ahead, and ask before every push after the
   key/token/email/path scan.
