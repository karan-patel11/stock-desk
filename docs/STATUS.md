# DOJI build status

Updated 15 Dec 2026, at the end of a build session. Read this right after `CLAUDE.md`. Keep it current: rewrite it
at the end of every session.

## Where the build is

| | |
|---|---|
| Branch | `doji/main` (pushed to `origin/doji/main` up to `e79683e`; later commits are local until Karan approves a push) |
| Phases done | **B0** branch, docs, engine draft, `doji` alias · **B1** event log and run store · **B2** trust layer v2 · **B3** connectors |
| Current phase | **B4 · Adapters, connect, doctor: at the gate, waiting for Karan's go-ahead.** B5 not started |
| Tests | **850 passed**, offline, `python -m pytest -q` (about 21 s) |
| Last code commit | `doji connect` (see `git log`) |

Phase gates, as measured:
- **B1:** in-process streaming p50 ≈ 0.2 ms, p95 ≈ 0.5 ms (gate < 50 ms); across processes p50 ≈ 28 ms, p95 ≈ 53 ms.
- **B2:** fault injection 139/139 typed fact faults caught across 12 fault types, plus event, analysis, prose and 17/17
  verdict faults; 0 false alarms on clean fixtures; confidence identical on 4,320 input combinations scored twice.
- **B3:** fixtures for each of the 7 connectors, typed errors as `fetch_done` statuses, a second run makes no request
  (cache), SEC pacing measured at a worst 7 requests in any second (30 requests from 6 threads, 150 ms apart);
  SEC older-filings pages read when a window needs them.
- **B4 gate:** `tests/test_engine_adapters.py` (99 tests) and `tests/test_connect.py` (11), all offline.
  - Mocked transport: Anthropic and OpenAI-compatible (OpenAI, Gemini base URL, local Ollama) through a fake
    transport; request shape (no tools), key precedence, parsing, token-cap stops, typed errors, model lists.
  - Claude Code: the subprocess env is the allow-list only. OpenAI, Gemini, Slack, SMTP, AWS and `DOJI_*` keys set
    in the parent never reach it. Its cwd is an empty `doji-cc-*` temp folder, deleted afterwards. The prompt goes
    on stdin, never in argv.
  - Redaction: key shapes, env values named `*_KEY/*_TOKEN/*_SECRET/*_PASSWORD`, provider error text, CLI stderr,
    `doji connect` output.
  - Tests first: 80 tests written against `adapters.py` as it stood (all passed), then 19 that failed on real defects,
    fixed in the next commit (see BACKEND.md).
  - The doctor leak scan was already in (B3 session).

## Live section check, AAPL / JPM / XOM (15 Dec, scratch home, nothing committed)

Connectors precedent, deals and filings. 66 SEC requests the first time, at most 7 in any one second. A re-run after
the fixes made 2 requests (NKE's 10-K), the rest came from cache.

| Ticker | precedent | filings Item 1A | filings segments |
|---|---|---|---|
| AAPL | 40 distinct events 2017-05 to 2026-11, none merged; the 27-day gap is the real 2 Jan 2019 guidance 8-K (item 2.02), a separate event; n = 40/39/39/36 | starts "Item 1A. Risk Factors", 86,657 characters, ends at its last risk factor | **break, fixed:** Note 14 ran on through both auditor's reports to Item 9; now ends at the auditor's report heading, 4,164 characters |
| JPM | **fails in the engine:** no sector ETF mapping (see open decisions). With `--etf XLF` by hand: 40 events 2017-01 to 2026-10, none merged, n = 40/40/39/36 | **break, fixed:** ended with the page footer "31 / Parts I and II"; now trimmed, 112,855 characters | **break, fixed:** not found. The note is "Note 32 – Business segments & Corporate"; now found, 15,960 characters, its trailing "Notes to consolidated financial statements" header trimmed |
| XOM | **fails in the engine:** no sector ETF mapping. With `--etf XLE` by hand: **only 2 events** (see open decisions) | **no_data:** no 10-K under the ticker's CIK (see open decisions) | no_data |

NKE was re-run after the fixes and is unchanged (97,519 and 10,285 characters).

Also seen (deals, outside this check's scope): JPM shows 165 "stake" filings in five years. Most are 13G/13D that
JPMorgan filed as an investor in other companies (accession prefix 0000019617); they appear in JPM's own submissions
list too. See open decisions.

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

New from the 15 Dec live check and B4 (nothing changed for these; each needs Karan's call):
- **Precedent sector ETF in the engine.** The connector passes no `--etf`, and `sector_etf.json` maps only NKE, AAPL
  and MSFT, so precedent is `failed` for every other ticker (JPM, XOM). In v1 the chief passed `--etf`, but models
  have no tools now. Options: an owner-approved overrides list, SIC ranges, or a controller step that picks the ETF
  from a curated table. Not SPY by default (that is a different measure).
- **XOM successor CIK.** The SEC ticker map now gives XOM as ExxonMobil Holdings Corp (CIK 0002115436). Its first
  filing was an 8-K12B on 1 Jul 2026, and the history is under the old CIK. Effects: filings is no_data (no 10-K yet),
  and precedent finds 2 events, flagged only as small_sample. fund and move were not run, but they read the same CIK.
  Options: a curated successor → predecessor CIK map, or detect 8-K12B and fail closed with "history under the
  predecessor issuer". Submissions JSON does not name the predecessor.
- **deals for companies that also file as holders (JPM, other banks and asset managers).** Telling "filed about
  this company" from "filed by this company" needs each filing's header (SUBJECT COMPANY vs FILED BY): one SEC
  request per 13D/13G. The accession prefix is only a hint, since filing agents file for others.
- **ANTHROPIC_API_KEY reaches the Claude Code subprocess** (it is on the allow-list, and it is not another
  provider's key, so the gate holds). If it is set, Claude Code may bill that key rather than the user's Pro/Max
  sign-in. Keep it, or drop it from `_CLI_ENV`?
- Done without asking, easy to revert: `redact()` also strips env values named `*_PASSWORD`, so
  `DOJI_SMTP_PASSWORD` (B9) is covered. CONTEXT §18 lists only `*_KEY/*_TOKEN/*_SECRET`.

Carried over:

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
- `filings.py`: section finding confirmed on NKE, AAPL and JPM only; other 10-K layouts are untested.
- `common.fetch_prices`: yfinance thread safety; Yahoo calls are serialised behind one lock.
- `engine/confidence.py`: rules where CONTEXT §7 is silent follow v1 (A13).
- `engine/adapters.py`: Claude Code JSON field names (and whether a usage-limit error says "rate limit") until a
  live call; Gemini through the OpenAI-compatible endpoint; newer OpenAI models may want `max_completion_tokens`
  instead of `max_tokens`; Anthropic `/models` is read as one page of 100 (no paging).
- Live-checked so far: precedent, deals and filings on NKE only. fund, tech, news and move have not been run live in
  the engine; the opt-in live check is `scripts/smoke_live.sh`.

## What the next session does first

1. Read `CLAUDE.md`, this file, then `docs/BUILD_PLAN.md` § B5.
2. Run `python -m pytest -q` and confirm **850 passed** before changing anything.
3. Wait for Karan's go-ahead past the B4 gate and his calls on the open decisions above (ETF mapping, XOM successor
   CIK, deals holder filings, ANTHROPIC_API_KEY in the Claude Code env).
4. Worth doing when a key or sign-in is at hand: one live `doji connect` without `--offline`, and one live Claude
   Code call, to confirm the JSON field names (UNVERIFIED).
5. Report the test count at each gate, stop for Karan's go-ahead, and ask before every push after the
   key/token/email/path scan.
