# DOJI build status

Updated 15 Dec 2026, at the end of a build session. Read this right after `CLAUDE.md`. Keep it current: rewrite it
at the end of every session.

## Where the build is

| | |
|---|---|
| Branch | `doji/main` (pushed to `origin/doji/main` up to `c425238`; later commits are local until Karan approves a push) |
| Phases done | **B0** branch, docs, engine draft, `doji` alias · **B1** event log and run store · **B2** trust layer v2 · **B3** connectors |
| Current phase | **B3 fixes from the live NKE run** (below), then **B4 · Adapters, connect, doctor** |
| Tests | **726 passed**, offline, `python -m pytest -q` (about 20 s) |
| Last code commit | `1e0e87a` doctor: fail on any credential-shaped value in DOJI files (rule 4) |

Phase gates, as measured:
- **B1:** in-process streaming p50 ≈ 0.2 ms, p95 ≈ 0.5 ms (gate < 50 ms); across processes p50 ≈ 28 ms, p95 ≈ 53 ms.
- **B2:** fault injection 139/139 typed fact faults caught across 12 fault types, plus event, analysis, prose and 17/17
  verdict faults; 0 false alarms on clean fixtures; confidence identical on 4,320 input combinations scored twice.
- **B3:** fixtures for each of the 7 connectors, typed errors as `fetch_done` statuses, a second run makes no request
  (cache), SEC pacing measured at a worst 7 requests in any second (30 requests from 6 threads, 150 ms apart);
  SEC older-filings pages read when a window needs them.

## Live SEC check, NKE (15 Dec, scratch home, nothing committed)

Matches the synthetic tests:
- precedent `--from-8k`: 40 events (2017-12 to 2026-10), event dates T1 with `available_at` = SEC acceptance time,
  5-day excess returns T2, 16:00 New York cutoff (accepted 16:16 EST → next session), n = 40/40/39/35 for the
  5/30/90/250 windows.
- deals: 13 stake filings (`SC 13G/A`, `SCHEDULE 13G`, `SCHEDULE 13G/A`) and 5 deal 8-Ks in five years; counts derived.
- filings: latest 10-K found (accepted 2026-07-15), both parts stored with sha256.
- SEC older-filings page layout: NKE page 001 (2,001 filings, 1999–2015) parses with the `recent` column layout.
- Pacing and cache: 3 SEC requests in all, worst 1-second window 2.

Breaks the synthetic tests missed (fix first, see below):
1. **precedent double-counts quarters.** NKE files a second 8-K with item 2.02 two to seven days after many earnings
   releases (12 such pairs since 2015; 6 inside the 40 events used). Each counts as its own event, so windows overlap.
2. **filings Item 1A starts too early.** A cross-reference line in Item 1 ("Item 1A. Risk Factors, for additional
   discussion…") passes as a heading, so the stored part carries about 24,000 characters of Item 1 before the real
   "ITEM 1A. RISK FACTORS" heading. The end (Item 1B) is right.
3. **filings segments is the wrong section.** It stores the MD&A "SEGMENT INFORMATION" heading ("See Note 15 —
   Segment Information…") and what follows, not Note 15 itself.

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

1. **Precedent duplicates (break 1):** proposed rule: an 8-K item 2.02 accepted within 10 sessions of the previous
   one is the same event (keep the first). Needs Karan's yes before the fix.
2. **Publisher tiers:** `src/stockdesk/data/config/publisher_tiers.json` holds a proposed domain list; it applies only
   once `approved_by` is filled. Until then every headline is unrated.
3. From `docs/DECISIONS.md` "Open": `report_delta` streaming (decide at F3), desktop shell (A10), hedging and
   trading-style profiles, which factor feed first, Anthropic confirmation on launching the user's Claude Code,
   SEBI/US registration before any public launch, the logo kit.
4. Housekeeping for Karan: local `main` is behind `origin/main`; `docs/site/index.before-pitch.html` is untracked and
   untouched; the old news-gate checkout still holds the tags_8k pre-approval YAML; old commits with personal paths may
   remain unreachable on GitHub.

## UNVERIFIED (also in `docs/BACKEND.md` and code comments)

- `deals.py`: Schedule 13D (not 13G) in a subject company's submissions; NKE has none.
- `filings.py`: section finding is broken on NKE (breaks 2 and 3).
- `common.fetch_prices`: yfinance thread safety; Yahoo calls are serialised behind one lock.
- `engine/confidence.py`: rules where CONTEXT §7 is silent follow v1 (A13).
- `engine/adapters.py`: Claude Code CLI flags and JSON field names until a live run; Gemini through the
  OpenAI-compatible endpoint.
- Live-checked so far: precedent, deals and filings on NKE only. fund, tech, news and move have not been run live in
  the engine; the opt-in live check is `scripts/smoke_live.sh`.

## What the next session does first

1. Read `CLAUDE.md`, this file, then `docs/BUILD_PLAN.md` § B3 and § B4.
2. Run `python -m pytest -q` and confirm **726 passed** before changing anything.
3. Fix break 2 and break 3 in `src/stockdesk/filings.py`, each with a test built from the NKE shapes (synthetic
   text, nothing fetched committed):
   - Item 1A: a start must be a line that is only the heading (optionally a trailing page number), so a
     cross-reference sentence never starts the section;
   - segments: prefer a "Note N — Segment Information" heading; an MD&A heading that points to a note is not the
     note.
4. Ask Karan about the precedent duplicate rule (open decision 1); fix break 1 once he answers, with a test.
5. Re-run the live NKE check (scratch home, `SEC_USER_AGENT` from the environment or config.env) and record the
   result here. Then start **B4**: tests for `engine/adapters.py` as it stands (mocked transport, Claude Code env and
   empty cwd, redaction), then `doji connect` and the leak scan already added to `doji doctor`.
6. Report the test count at each gate, stop for Karan's go-ahead, and ask before every push after the
   key/token/email/path scan.
