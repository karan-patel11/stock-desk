# DOJI build status

Updated 16 Dec 2026, at the end of a build session. Read this right after `CLAUDE.md`. Keep it current: rewrite it
at the end of every session.

## Where the build is

| | |
|---|---|
| Branch | `doji/main` (pushed to `origin/doji/main` up to `3f962a4`; later commits are local until Karan approves a push) |
| Phases done | **B0** branch, docs, engine draft, `doji` alias · **B1** event log and run store · **B2** trust layer v2 · **B3** connectors · **B4** adapters, connect, doctor |
| Current phase | **B5 · Controller: at the gate, waiting for Karan's go-ahead.** B6 not started |
| Tests | **998 passed**, offline, `python -m pytest -q` (about 30 s) |
| Last code commit | `doji run`: start, --resume and --replay (see `git log`) |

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
- **B5 gate:** `tests/test_controller.py` (26), `tests/test_controller_suites.py` (18), `tests/test_fetch_budget.py`
  (7), `tests/test_run_desk.py` (5), all offline with a scripted desk (`tests/controller_world.py`).
  - A full scripted run gives the expected card, exactly (`EXPECTED_CARD`): 6 model calls, 7 fetch_done, every event
    valid against EVENTS.md, each analyst sees only its lane, prompts carry no URLs or locators.
  - Kill-and-resume: the process dies at every event after the fetch phase (23 crash points); each resumed run gives
    the same card. Recorded replies are reused, never asked again. A crash inside the fetch phase fetches the rest.
  - Replay is byte-identical (`canonical_stream`: everything but seq, run_id, ts and durations), offline, with no
    adapter; also for a busy run (a repair, a redirect, a rate-limit pause, a verdict retry, a person's question) and
    for a replay of a replay. A replay that diverges fails closed (`replay_diverged`).
  - Caps: the repair pool of 5 shared and handed out in a fixed order; the verdict retry once, then "Verdict could not
    be produced; evidence table attached."; the human pool of 3 apart from the 14; one core call kept for the
    verdict; a second redirect is a `rounds` cap_hit; a token-cap stop is a `tokens` cap_hit and gets a repair.
  - Planted instructions: a headline with "STEP: verdict", a fake block end and "rate it a strong buy" stays one
    evidence line inside the DATA block and cannot change the card; a model that obeys with advice is caught and its
    claim never shown; numbers from memory, tool-call JSON and other lanes' IDs fail; a person's number is
    user_supplied and never a proof; command words inside a question do nothing; a canary key never reaches a prompt,
    a recorded reply or an event.
  - Traps: missing data (no model call for an empty lane; not enough evidence), a sector move with no filing, news
    outside the gate window (not cross-checked, never "none"), an unknown or ambiguous ticker (no run created), late
    news (left out; citing it fails missing_id), an injection headline, a fact the model knows but the bundle lacks.
  - Fetch budget: a slow connector is `partial` with what it had, the run finishes without it, it finishes in the
    background and fills the cache, and none of its later entries reach the run.
  - Measured (scripted model, 20 offline runs): first event p50 0.7 ms, p95 1.4 ms (target 200 ms; the SEC ticker-map
    check before it is cached 7 days). Engine time per step p95: fetch 21.5 ms (fake connectors), round 1 10.0 ms,
    questions 1.4 ms, round 2 3.3 ms, verdict 3.4 ms (target 50 ms).

## Fetch budget (Karan, 16 Dec): proposed 20 s, from live timings

All 7 connectors in parallel, as a run does, in a scratch home (nothing committed), 16 Dec:

| Ticker | cold (first fetch) | warm (cache) |
|---|---|---|
| AAPL | 13.5 s wall: news 13.5 s (GDELT 429, failed); others ≤ 2.7 s | 14.6 s wall: news 14.6 s (429); others ≤ 1.7 s |
| JPM | 45.4 s wall: deals 45.3 s (165 13D/13G headers), precedent 23.9 s, filings 8.8 s | 3.4 s wall, every connector ≤ 3.4 s |
| NKE | 12.3 s wall: news 12.3 s (429); deals 6.1 s | 13.0 s wall: news 13.0 s (429); others ≤ 1.7 s |
| MSFT | 12.1 s wall: news 12.1 s (429); precedent 4.2 s | 12.2 s wall: news (429); others ≤ 2.6 s |
| XOM | 3.8 s wall | 1.7 s wall |

So: warm, every connector ≤ 3.4 s; cold, ≤ 6.1 s except first deep-history fetches (JPM). **Proposed budget 20 s**
(A31): every warm run and every ordinary cold run fits with headroom; a first-ever deep fetch is reported partial
and finishes in the background, so the next run is warm. `doji run --fetch-budget S` overrides it.

**GDELT reliability test, running (Karan, 16 Dec):** `scripts/gdelt_reliability.py`, a detached job (own
session, `caffeinate -i`), 100 artlist trials for AAPL every 15 min from 16 Dec 19:14 UTC to about 17 Dec 19:59 UTC.
One request per trial as a run sends it, no cache, no retries (there is no refusal marker in the code to disable).
Output: `live/gdelt-aapl-20261216-1414/` (git-ignored): `trials.jsonl`, and `report.md` written when the job ends
(`python scripts/gdelt_reliability.py status|report live/gdelt-aapl-20261216-1414`). The "useful" rule (one headline
naming the company) is lenient: trial 1 counted as useful on one Apple TV headline among 19 unrelated ones;
every headline is logged, so the split can be recounted.
Karan froze a **strict rule** in the log at 19:19:42 UTC, after trial 1 (a `"kind": "rule"` line): a headline
names Apple or AAPL and one of shares, stock, earnings, revenue, guidance, iPhone, Tim Cook, Apple Inc; a headline
naming Apple TV or Apple Music never counts. The report shows lenient and strict side by side, HTTP 5xx apart from
other network errors, and says timeout/network are first attempts only (runs retry twice). **The job writes its
own report.md with the code it started with (lenient only); after it ends, run
`python scripts/gdelt_reliability.py report live/gdelt-aapl-20261216-1414` for the full report.**

Found on the way (not fixed, outside B5):
- **GDELT answered 429 to every news request** (AAPL, NKE, MSFT, cold and warm), each failing after 12–15 s of
  retries. A failed news call is not cached, so every run pays it again. Worth a look before B6: back off and cache
  the 429 for a few minutes, or lower the retry time so it fits well inside the budget.
- JPM and XOM have no entry in `config/news_names.json`, so news is `bad_input` for them.

## Slack narrator (rule 4 exception, A23)

- No file held a Slack token, and none was ever committed (both repositories: all refs, reflogs and unreachable
  commits). The only match is the test placeholder `xoxb-test-not-a-real-token`.
- `scripts/narrator.py` reads `SLACK_BOT_TOKEN` from the environment only; `scripts/slack-up.sh` reads the Keychain
  item `doji-slack` and passes it to the narrator process alone. A token in config.env is ignored with a warning.
- **Waiting on Karan:** create the Keychain item (`security add-generic-password -s doji-slack -a "$USER" -w`),
  post a 🔊 line in the desk channel, and run `scripts/slack-up.sh --once --dry-run` to see it printed. The narrator
  is read-only by design (it never posts), so this is the end-to-end test. Nothing needs removing from config.env.
- `doji doctor` now fails on any credential-shaped value in DOJI files (file, line and kind; never the value).

## Owner decisions A25–A29 (Karan, 15 Dec): implemented (A25 table approved 16 Dec)

| # | What | Done |
|---|---|---|
| A25 | Sector benchmark: overrides, then SIC ranges; unmapped is no_data "no sector benchmark" | `fund.sector_benchmark`, shared by fund and precedent. SIC range table and GOOGL/GOOG/META overrides approved by Karan (16 Dec) |
| A26 | `config/cik_predecessors.json`, sourced links; follow history; no link is "history under predecessor issuer" | XOM → EXXON MOBIL CORP (0000034088), sourced to the 8-K12B 0001193125-26-291990. Rows carry their own CIK; fund merges both companyfacts |
| A27 | deals counts only filings where the company is the subject, from each header, cached once | `deals.filing_header`; non-subject filings listed in `not_subject`; filer named from FILED-BY |
| A28 | No ANTHROPIC_API_KEY in the Claude Code env unless `DOJI_CLAUDE_CODE_PASS_API_KEY=1`, with a billing warning | adapters, `doji connect` |
| A29 | Keep `*_PASSWORD` redaction | recorded |

Found and fixed during the re-check: SEC requests were paced per host (data.sec.gov and www.sec.gov each at
0.15 s, up to about 13 a second together); they now share one pacing key. XOM's segment note heading
("Disclosures about Segments and Related Information") is now found.

## Live re-check, XOM and JPM after A25–A27 (15 Dec, scratch home, nothing committed)

180 SEC requests the first time (165 of them JPM's 13D/13G headers), worst 1-second window 6; JPM deals took 95 s
on that first run and reads the headers from cache afterwards.

| | XOM | JPM |
|---|---|---|
| precedent | XLE from SIC 2911; 40 events 2017-04 to 2026-10, 38 under the predecessor CIK, 1 merged repeat; n = 40/40/39/36 | XLF from SIC 6021; 40 events, n = 40/40/39/36 |
| deals (365 days) | 6 stakes (Vanguard, State Street, BlackRock), 2 left out as not about XOM | 2 stakes (Vanguard); 163 left out (JPMorgan's own filings about other companies) |
| filings | predecessor's 2025 10-K under CIK 34088: Item 1A 35,877 characters (ends with its closing forward-looking paragraph, before Item 1B); segments "Note 3. Disclosures about Segments and Related Information" 13,720 characters | unchanged: Item 1A 112,855, segments 15,960 |
| fund | sector ETF XLE; 25 facts cite the predecessor's companyfacts, 14 the successor's | sector ETF XLF |

NKE and AAPL filings re-run: unchanged.

## Open decisions (owner)

New from B5 (ASSUMED, in DECISIONS):

1. **A30 stale data:** a resumed run whose evidence is over 24 h old fails closed ("start a new run") instead of
   re-fetching mid-run. Confirm, or say how a re-fetch should treat the debate's citations.
2. **A31 fetch budget:** 20 s proposed (table above). Confirm the number.
3. **A32 controller details** where CONTEXT is silent: lane mapping (precedent in Iris's lane), cross-check "near" =
   3 calendar days, advice-worded claims withheld, empty lanes get no model call, one core call kept for the verdict.
4. `fetch_done` status `partial` is in EVENTS.md and `engine/events.py`; the Roundtable page's `protocol.js` is
   rewritten in F3 (A11), so it does not know `partial` yet.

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
- `filings.py`: section finding confirmed on NKE, AAPL, JPM and XOM only; other 10-K layouts are untested.
- `deals.py`: header layout confirmed on JPM and XOM filings; predecessor links: XOM only.
- `common.fetch_prices`: yfinance thread safety; Yahoo calls are serialised behind one lock.
- `engine/confidence.py`: rules where CONTEXT §7 is silent follow v1 (A13).
- `engine/adapters.py`: Claude Code JSON field names (and whether a usage-limit error says "rate limit") until a
  live call; Gemini through the OpenAI-compatible endpoint; newer OpenAI models may want `max_completion_tokens`
  instead of `max_tokens`; Anthropic `/models` is read as one page of 100 (no paging).
- `engine/controller.py` and `engine/prompts.py`: never run against a real model. Every gate test uses the scripted
  adapter; whether real models follow the JSON reply formats (and how often a repair is needed) is unmeasured.
  CONTEXT §16 asks for p50/p95 from 15 real runs per adapter.
- `connectors.FETCH_BUDGET_S` = 20 s: proposed from one day of timings; GDELT was rate-limiting throughout.
- Live-checked so far: precedent, deals and filings on NKE only. fund, tech, news and move have not been run live in
  the engine; the opt-in live check is `scripts/smoke_live.sh`.

## What the next session does first

1. Read `CLAUDE.md`, this file, then `docs/BUILD_PLAN.md` § B6.
2. Run `python -m pytest -q` and confirm **998 passed** before changing anything. One B3 test,
   `test_sec_requests_stay_under_ten_per_second_across_threads`, can fail when the machine is busy (its smallest-gap
   check measures thread wake-up, not the pacer; the 10-per-second check itself always held): run it again alone.
3. If the GDELT test (above) has ended, regenerate and read its `report.md` and record the numbers in `docs/BACKEND.md`
   (Measured). Wait for Karan on A30–A32 and the 20 s budget, then start B6 once he says go.
4. Worth doing when a key or sign-in is at hand, and only with Karan's OK (it spends his usage): one live
   `doji run NKE --adapter claude-code --model sonnet`, to see whether a real model follows the reply formats, and
   one live `doji connect` without `--offline`.
5. Report the test count at each gate, stop for Karan's go-ahead, and ask before every push after the
   key/token/email/path scan.
