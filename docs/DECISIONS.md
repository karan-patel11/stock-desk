# DOJI decisions log

**DECIDED** = owner approved · **ASSUMED** = Claude's recommended default, used because the owner said "works" without confirming each one. Karan can change any ASSUMED line; Claude Code then updates the affected code and docs together.

## Product and scope
| # | Decision | Status | Date |
|---|---|---|---|
| P1 | Name is DOJI by KAPS (formerly Stock Desk); the owner is firm. Trademark clearance not done; the risk is the owner's | DECIDED | 15 Dec |
| P2 | Research lab, not a tipping tool. No buy/sell, no targets | DECIDED | 7 Dec |
| P3 | Audience: analysts and serious investors (replaces "learners") | ASSUMED (C3) | 15 Dec |
| P4 | Two surfaces: Desk (terminal, no characters) and Roundtable (3D room, conversation only) | DECIDED | 14–15 Dec |
| P5 | Backend complete first, then frontend | DECIDED | 15 Dec |
| P6 | Development happens in Claude Code on the owner's Mac | DECIDED | 15 Dec |
| P7 | Priorities: latency and flow | DECIDED | 15 Dec |
| P8 | Downloadable desktop app (this supersedes the 26 Nov "no GUI installers in v1") | DECIDED | Dec |
| P9 | Search bar, customizable grid layout, portfolio settings, autorun tracking, daily digest, "surreal" web and app experience | DECIDED | 15 Dec |
| P10 | Clear user-facing statement of what DOJI delivers (research outcomes, never returns) | DECIDED | 15 Dec |
| P11 | US first; India as a separate pack after v1 | DECIDED | 30 Nov |

## Architecture
| # | Decision | Status |
|---|---|---|
| A1 | Own engine: blackboard plus event log; Switch retired to legacy | DECIDED (26 Nov) |
| A2 | Models have no tools; code fetches everything first | DECIDED |
| A3 | Local only, 127.0.0.1, no credential storage, zero telemetry | DECIDED |
| A4 | **Agent design = 27 Nov version:** typed claims (fact/event/analysis), confidence v2, budget 8 + 5 + 1, round 2 passes claims not stances, unsupported_shift | ASSUMED (C1) |
| A5 | Crew: Yoko (chief), Theo (fundamental), Iris (technical), Remy (news), Jev (code verifier) | DECIDED (13–14 Dec) |
| A6 | Cross-checks via Yoko; redirects between lanes; user can ask agents directly (user input is unverified) | DECIDED (14 Dec) |
| A7 | Keep package name `stockdesk` until the branches are merged; rename last | ASSUMED (C5) |
| A8 | Default AI route chosen after measuring Claude Code vs API key on 15 runs each | ASSUMED (C5) |
| A9 | Roundtable 3D: Three.js (vendored) room with 2D crew cutouts | ASSUMED |
| A10 | Desktop shell: decided at the packaging phase (PROPOSED: Tauri plus a bundled Python sidecar) | OPEN |
| A11 | Event contract: `docs/contracts/EVENTS.md` wins over the Roundtable v0 frontend's contract (`protocol.js`, `roundtable-events.md`). Phase F3 rewrites `web/protocol.js` to match EVENTS.md exactly, with strict field lists. The v0 build is kept under `web/legacy-roundtable-v0/` for reference only; nothing serves it | DECIDED (15 Dec) |
| A12 | Verdicts must carry the disclaimer; `advice_scan` is `{checked, matches[]}` and must be checked and empty; FAIL results carry a CONTEXT §6 failure code. `doji purge --all` deletes the whole store (runs, events, verdicts, alerts, theories, graph, exposures, scorecard); `--run` deletes that run only | DECIDED (15 Dec) |
| A13 | Confidence v2 (`engine/confidence.py`) follows CONTEXT §7; where §7 is silent it keeps v1: start at medium, one level down per penalty (uncorrected citation failure, news opposing the direction, precedent not run or < 3 events); high only with no penalties, all checked citations passing and every primary agreeing; long at most medium; news no_data treated like thin coverage (KEEP); a non-primary's stance has no effect; user_supplied citations left out; a primary split means "differs from consensus" (low). v1 `stockdesk confidence` is unchanged | ASSUMED (B2) |
| A14 | The look-ahead guard and the tier rule use the 8 failure codes: an entry available after the run's as-of time fails as `missing_id` (it did not exist yet); a fact or event resting on a `user_supplied` or `excluded` entry fails as `wrong_fact`. `available_at` defaults to `retrieved_at`; a derived entry is available no earlier than its latest input. Connectors set real availability times (SEC acceptance, bar close) in B3 | ASSUMED (B2) |
| A15 | Derived evidence takes the weakest tier of its inputs (already enforced in `common.write_evidence`). Precedent figures are moved to T2 in B3 | DECIDED (15 Dec) |
| A16 | `unrated` evidence (news until B3 assigns publisher tiers) may back event claims only: never a fact claim, a proof or confidence. Such failures read `wrong_fact: unrated source ...` | DECIDED (15 Dec) |
| A17 | EVENTS.md is strict: a payload may carry only its listed keys (required plus optional); `engine/events.py` rejects any other key | DECIDED (15 Dec) |
| A18 | Only T1–T4 back a fact claim or a proof (CONTEXT §6). `company_statement` (press-release wires) is treated like `unrated`: event claims only. News publisher tiers live in `config/publisher_tiers.json`, applied only once `approved_by` is filled; until then every headline stays unrated | DECIDED (15 Dec) |
| A19 | `available_at` per source: SEC facts and filings = acceptance time; daily bars = the 16:00 New York close, or the fetch time if the bar was still forming; GDELT headlines = seendate; curated config and SEC metadata = fetch time; a derived entry = its latest input. A live run's as-of time is when its fetch phase ends (set by the controller, B5); a replay's is the chosen past time | DECIDED (15 Dec) |
| A20 | Precedent from SEC: `precedent --from-8k` uses every 8-K with item 2.02 (via `tags_8k`), the newest 40 (about ten years), reading SEC's older-filings pages back eleven years when the recent block is short, windows 5, 30, 90, 250; caller-supplied dates stay possible and stay unrated | DECIDED (15 Dec) |
| A21 | Remy (news) keeps lowering confidence when its stance opposes the direction, even while headlines are unrated. A16's "never confidence" covers citations: unrated entries are not counted in the citation checks | DECIDED (15 Dec) |
| A22 | SEC filings older than the submissions `recent` block are read from its older-filings pages (`filings.files`) whenever a connector's window reaches past `recent`; an unreadable page fails the call (source_unavailable), never a silently short list | DECIDED (15 Dec) |
| A23 | Rule 4 exception, worded by Karan: "DOJI code never writes, reads or stores credentials. User-run launcher scripts in scripts/ may read a secret the user stored in their own Keychain or password manager, and pass it to DOJI only as an env var for that process. No DOJI code calls the Keychain." First use: `scripts/slack-up.sh` for the Slack narrator | DECIDED (15 Dec) |
| A24 | Precedent repeats: an item-2.02 8-K reaching the market within 10 sessions of the previous item-2.02 8-K is the same event. The event keeps the earliest filing (its session, URL and acceptance time); its evidence locator and `filings` list every merged accession. The 40 are distinct events, and SEC is read further back (to sixteen years, once) when eleven years hold fewer. Filings before the price history are skipped with a warning | DECIDED (Karan, 15 Dec) |
| A25 | Sector benchmark: per-ticker `overrides` first, then the company's SEC SIC code through `sic_ranges` in `config/sector_etf.json` (Select Sector SPDRs). `--etf` by hand still wins. An unmapped ticker fails closed as no_data "no sector benchmark", never SPY. The range table was written by Claude on 15 Dec from the SIC manual's divisions; Karan reviews it | DECIDED (Karan, 15 Dec; table ASSUMED until reviewed); SIC range table and GOOGL/GOOG/META overrides approved (Karan, 16 Dec) |
| A26 | Successor issuers: `config/cik_predecessors.json` links a successor CIK to its predecessor, each link sourced (the reorganization filing: accession, URL, quoted wording) with the date the successor took over. SEC connectors follow history across linked CIKs (predecessor filings before that date, fund facts from both). With no link, a CIK whose record starts with an 8-K12B/8-K12G3 inside the needed window fails as no_data "history under predecessor issuer", never a short sample | DECIDED (Karan, 15 Dec) |
| A27 | deals counts a Schedule 13D/13G only when the company is its subject: each filing's SEC header (`<accession>.hdr.sgml`, SUBJECT-COMPANY vs FILED-BY) is fetched once and cached (a filed header never changes). A header that cannot be read fails the call (source_unavailable), never a silently shorter count. The filer's name is reported from the same header | DECIDED (Karan, 15 Dec) |
| A28 | The Claude Code subprocess does not receive `ANTHROPIC_API_KEY` by default, so it uses the user's own Claude sign-in. `DOJI_CLAUDE_CODE_PASS_API_KEY=1` (env or config.env; a setting, not a credential) opts in, with a warning on every `doji connect` and once per process on use that Claude Code will bill that key | DECIDED (Karan, 15 Dec) |
| A29 | `redact()` also strips env values named `*_PASSWORD` (DOJI_SMTP_PASSWORD), in addition to `*_KEY`, `*_TOKEN`, `*_SECRET` | DECIDED (Karan, 15 Dec) |
| A30 | Stale evidence (fetched more than 24 h before the verdict, CONTEXT §5) fails the run closed as `stale_data` ("start a new run") instead of re-fetching inside it: a re-fetch would give new evidence IDs that the debate never saw. Only a resumed run can hit it | ASSUMED (B5; Karan to confirm) |
| A31 | Fetch budget (Karan, 16 Dec): the fetch phase has a time budget; a connector still running reports `fetch_done` status `partial` with the entries it wrote by then, keeps filling the cache in the background, and never blocks the run. Its thread is sealed: nothing it writes afterwards reaches the run. **Budget 20 s** (`connectors.FETCH_BUDGET_S`, `doji run --fetch-budget`), proposed from live timings on 16 Dec: warm cache at most 3.4 s per connector, cold at most 6.1 s except first deep-history fetches (JPM precedent 23.9 s, deals 45.3 s) | Rule DECIDED (Karan, 16 Dec); 20 s PROPOSED |
| A32 | Controller details where CONTEXT is silent: lanes are fundamental = fund, filings, deals; technical = tech, move, precedent; news = news. Cross-checks use move's own evidence: a filing is "near" a news date within 3 calendar days; dates outside the sessions move checked are not cross-checked (said so to Yoko), never reported as "none"; move now reports 60 sessions (about news's 90 days). A lane with no usable evidence gets a code-written no-data report without a model call. A claim with advice wording is never shown (its FAIL stays in the verification event); a report left with no claims is withheld and counts as no data. Repair slots in a parallel step go to units in a fixed order (reproducible). The core budget keeps one call for the verdict, so a redirect needs room; a second redirect is a `rounds` cap_hit | ASSUMED (B5) |

## Research and signals (D1–D8, record file 11)
| # | Decision | Status |
|---|---|---|
| D1 | News & Events (Remy) replaces sentiment | ASSUMED (C2) |
| D2 | GDELT tone dropped as a signal; tone only as an event property; GDELT not used for India | ASSUMED |
| D3 | Precedents with n < 30 shown as cases; never raise confidence | ASSUMED |
| D4 | Agreement counts only across independent evidence types; news can only lower confidence | ASSUMED |
| D5 | Technical agent leads with tested signals: gated 5-day reversal; long momentum only when breadth ≥ 60%; medium marked weak; RSI/SMA as description only | ASSUMED |
| D6 | Spec frozen as v1: labels d250e7…, 7.01 = news. Later changes are numbered, pre-declared variants | ASSUMED |
| D7 | India thresholds: 1% two-listing check, 30% corporate-action check, 60-min merge window, 90% accuracy bars | ASSUMED (applies when the India pack is built) |
| D8 | Yahoo/Kaggle data fine for personal research; nothing public until a licensed source or legal review | ASSUMED (C4) |
| — | tags_8k v2 approved; 5.02 = news; 7.01 = news (variant A) | DECIDED (29–30 Nov) |
| — | SEC acceptance times UTC → New York with a 16:00 cutoff | DECIDED |
| — | 8-K labels deterministic, using the "Tagging for Correct Aggregation" method | DECIDED |

## Tracking, alerts, digest, theories
| # | Decision | Status |
|---|---|---|
| T1 | Autorun has two tiers: code-only watch checks (0 AI calls) and full reviews only on material change; 5 full reviews per day by default | ASSUMED |
| T2 | Digest in-app plus desktop notification by default; optional email through the user's own SMTP via env vars, nothing stored | ASSUMED (C6) |
| T3 | Knock-on alerts show the link and its sources; no predicted impact unless measured | ASSUMED (C7) |
| T4 | Theories: AI proposes chains; code checks each link (sourced or "assumption"); labelled unconfirmed; watch list; scored hit, miss or unclear; scorecard per chain type | DECIDED (15 Dec, "works") |
| T5 | Exposure tags come from the company's own filings (10-K risk factors, segments), with exact quotes | DECIDED (15 Dec) |

## Open (owner to decide)
- Token streaming event (`report_delta`) for perceived speed: decide at frontend phase F3.
- Desktop shell technology (A10).
- Hedging views and trading-style profiles: requested, not designed.
- Which optional factor feeds to add first (weather, crops, commodities), after checking their terms.
- Ask Anthropic to confirm that a free open-source tool may launch the user's Claude Code.
- SEBI and US registration questions before any public launch.
- Logo kit: name clearance, hand-drawn lettering vs an OFL font, native Figma file, favicon wing gap, minimum width, clear space, wing angle.

## Loose ends carried from research (record file 09)
1. US out-of-sample test 2018–2026 with SPY (most important).
2. Survivorship: 302 companies without an SEC ID; no delisted prices (disclose).
3. NYSE half-day sessions mis-timed (add a static list).
4. Peer-propagation test on 8-K data 2004–2017 (decides whether graph links can ever claim impact).
5. Earnings-surprise test (EPS history is already in fund.py).
6. Text labels for 8-K items 8.01 and 5.02 (90% on 200 labelled).
7. ~~Settle the 383 vs 384 test count~~: 384 on `feat/news-gate` (committed and merged into `doji/main` in B0; the
   README there still says 383). Still open: push `feat/news-gate`; delete `tags_8k_v2_pre_approval.yaml` (in the local
   research folder on the owner's Mac, outside the repo).

---

## Stock Desk record (6 Nov – 15 Dec 2026)

This is the decision log of the code as it is built today, carried over unchanged from Stock Desk (merged in B0).
It records what was built and why. **Where it conflicts with the DOJI tables above, the tables win.** Known
conflicts, to be resolved in the phase that touches them:

- Rule 4 ("Switch stays central") is superseded by A1 (own engine; Switch retired to legacy).
- Rule 6 (dependencies) is superseded by `CLAUDE.md` rule 8 (pytest at run time for tests; vendored Three.js for the
  Roundtable only).
- "Sentiment" is superseded by D1 and D2 (News & Events replaces sentiment; GDELT tone only as an event property).
- "Packaging" (pipx from git, no GUI) is superseded by P8 (downloadable desktop app); pipx stays the dev install.
- "Not built: percentage confidence scores" and the confidence rules here are the v1 rules; confidence v2 (A4,
  CONTEXT §7) replaces them in B2.
- Rule 9 (CLI error codes): B0 adds `bad_output` to `common.ERROR_CODES` for the engine only (a model reply that
  failed a schema or trust check; the engine draft already raised it). CLI tools still return only the four codes.
- **RESOLVED 15 Dec (A23):** the narrator reads `SLACK_BOT_TOKEN` from the environment only, started by
  `scripts/slack-up.sh` from the Keychain item `doji-slack`; a token in config.env is ignored with a warning, and
  `doji doctor` fails on any credential-shaped value in DOJI files. No file held a token, and none was ever committed
  (all refs, reflogs and unreachable commits checked). Original note: `CLAUDE.md` rule 4 says no credential is ever stored in a file. `stockdesk init` writes
  `~/.stockdesk/config.env` with `SEC_USER_AGENT` (not a credential), but `scripts/narrator.py` reads
  `SLACK_BOT_TOKEN` from that same file (`config.env.example` documents it). Not changed in B0. (The "`.env` is no
  longer read" line under Packaging below is still true for the tools.)

Design decisions for Stock Desk, locked on 2026-11-06 and updated through 2026-11-08. Each section says what is
built, what is deferred and what is not done.

### Rules for every change

1. No number without evidence: every number shown comes from a tool and carries an evidence ID.
2. Fail closed: missing data is an explicit error or "no data", never a guess.
3. Research, not advice: outlooks are Bullish, Bearish or Neutral only. No buy/sell, no price targets, nothing
   "guaranteed". Every verdict ends with "Research only, not financial advice."
4. Switch stays central: agents talk only through the Switch room.
5. Reproducible: no hard-coded paths or secrets in the repo; configuration in `~/.stockdesk/config.env`. Machine paths
   are written only on the user's machine, by `stockdesk init` and `stockdesk template`.
6. Dependencies: requests, pandas, yfinance at run time; pytest (dev) and PyYAML (optional); setuptools to build.
   Nothing else without asking (no click, typer, platformdirs, rich).
7. pytest passes with networking disabled.
8. One feature per commit, never squashed.
9. CLI contract: one JSON object on stdout; error codes no_data, source_unavailable, bad_input, rate_limited.

### Evidence and verification (built)

- Every evidence entry has `source_tier`: T1 (SEC) or T2 (yfinance market data, "unofficial, disclosed"). The news
  tiers T3 and T4, and the labels company_statement and excluded, are defined but not applied, because tiered news
  weighting is deferred (see Sentiment). Every news entry is `unrated`. A derived entry takes the weakest tier of its
  inputs (T1 > T2 > T3 > T4 > the rest). Old ledgers are never rewritten.
- Our reading, open to change: the curated peer and sector-ETF config entries in `fund.py`, and the caller-supplied event
  dates in `precedent.py`, are `unrated`. So precedent excess returns are `unrated` too.
- Verification is an append-only log, `evidence/<run>/verifications.jsonl`; the latest record per ID wins. `verify.py E12
  --withdraw` records a withdrawn claim.
- Report-mode rows record `source` (the `--text-file` base name, not the path, so no home directory lands in a run)
  and `source_sha256` (hash of the exact text checked); the ADVICE row adds `numbers` and `uncited` counts. Added for
  the evaluation (24 Nov 2026): without them a log line can't be traced to the report it checked, and uncited numbers
  were never stored. Additive only; older logs lack the keys and every reader ignores unknown keys.
- Citation pass rate: IDs with a check, minus withdrawn ones; share whose latest result is PASS.
- `confidence.py` decides confidence by fixed rules (README, "How confidence works"). Sentiment can only lower it.
  Long term is capped at medium, and so is any horizon with an analyst not_measured or no_data. No percentage scores.
  A run with zero evidence entries is refused with `no_data` (24 Nov 2026): no label without evidence. `no_data`, not
  `bad_input`, because the run id is valid and what is missing is data, the same code `evidence_table.py` uses. If precedent was not run, only "no precedent check" applies, not
  also "fewer than 3 events". Medium uses the smaller event count of its 30- and 90-day windows.
- `evidence_table.py` renders the run's ledger for the verdict document.
- GDELT calls are spaced at least 5.5 s apart across processes, cached, and return `rate_limited` on HTTP 429 without
  retrying.

### Sentiment (tier weighting deferred)

- **Tiered, weighted sentiment is deferred: GDELT has no per-article tone (tested; ToneChart lists about 29% of
  articles in integer bins).** The design was tone weighted by source tier (`config/source_tiers.json`, curated,
  editable), a headline-only factor for paywalled outlets, de-duplication of reposts, 14/30/90-day windows, and
  "insufficient_coverage" below a minimum weight. It needs a tone for every article.
- The test (2026-11-07, query `Nike`, 30 days): ArtList JSON has no tone field documented. ToneChart returned 24 integer
  bins (-12 to +11) covering 504 articles. Each bin lists at most 10 articles, with only `title` and `url`: 145 of
  504 were listed. A listed article's tone is its bin, not an exact value.
- A smaller "trusted sources only" version was considered: one ToneChart per tier, with a `domainis:` OR filter,
  combined by tier weight. **Not built:** the one test request for the domain filter was refused (HTTP 429), so
  whether GDELT accepts `domainis:` joined with OR is untested.
- **What runs instead (interim mode):** `news.py` returns one 90-day GDELT average tone over all matching articles,
  labelled "unweighted, tiers not applied". Short and medium get `not_measured`; long reads the tone at -1.0 / +1.0.
  News tone can only lower confidence.
- `not_measured` is not `no_data`. `confidence.py --sent not_measured` gives no penalty and adds the reason
  "sentiment: not measured for <horizon> (interim mode)". **Revised 24 Nov 2026 (CAP):** any horizon with an analyst
  `not_measured` or `no_data` is capped at medium, a ceiling applied after the penalties. Reason: high should not be
  reachable on a horizon where one of the three analysts measured nothing. Effect: short and medium can't be high in
  interim mode. Re-scoring the 6 complete 7 Nov runs changed 4 of 18 horizon labels, all high to medium
  (r-20261107-05 and r-20261107-08, short and medium); the other 14 are unchanged.
- `no_data` keeps its -1: that covers a failed or refused news call, a missing 90-day tone, and insufficient_coverage.
  Counting the missing 14- and 30-day windows as `no_data` would force short and medium confidence to low on every
  run, so they are `not_measured`. Sentiment's stance never counts toward high; since CAP, its absence blocks high.

### Horizons and output (built)

- Fixed horizons: short (1–4 weeks), medium (3–6 months), long (1–3 years). Tools run once with the widest settings
  (12 quarters, 2y, 90 days, precedent windows 5/30/90/250); every horizon reads the same evidence.
  `precedent.py` accepts windows up to 250 sessions.
- `round.py` stores the goal (`start --goal`, `goal`). With no goal, next_action says to ask. The goal picks the
  headline horizon (all: medium) and where round-2 questions focus; all three horizons are always computed.
- desk-chief asks the goal question in fixed wording, sends one scope line per analyst, takes direction per horizon
  from cited evidence, and takes confidence only from `confidence.py`.
- Fixed verdict card format, three layers: card in the channel, debate in the thread, evidence table in the verdict
  document. Posting the card as a new top-level message relies on what the 2026-11-05 desk run showed (the chief
  started a top-level message); the Switch docs do not describe it.
- Every agent message ends with one "🔊 " plain-English line of at most 25 words. In the card it comes just before the
  disclaimer, as the card format shows.
- Room alias `chief` for desk-chief, from the documented room `aliases:` field. Not yet seen working in Slack.

### Narrator (built)

- `scripts/narrator.py`: read-only Slack listener that speaks "🔊 " lines locally with `say` or `espeak`. It may call
  only conversations.history and conversations.replies; it never posts and never talks to agents.
- Speaks only messages posted after it started, each line once. It finds thread parents up to 120 minutes back.
- SLACK_BOT_TOKEN and SLACK_CHANNEL_ID come from `.env`. Tests use hand-written fixtures in Slack's documented
  response shape, because no real responses were recorded.

### Packaging (built 2026-11-08)

- **Install channel: pipx from git.** `pipx install git+https://github.com/karan-patel11/stock-desk` gives one
  isolated `stockdesk` command. **No PyPI for v1**: nothing is published anywhere. If PyPI is wanted later, first check
  whether the name `stock-desk` is taken.
- **One command, subcommands 1:1 with the tools.** Same arguments and the same JSON contract; `tools/<name>.py` stays
  as a deprecated shim. Tool output was compared byte for byte before and after packaging (mocked offline run of
  every tool). argparse only, stdlib; setuptools build backend.
- **Data home `~/.stockdesk`.** Precedence: the `STOCKDESK_HOME` environment variable, then `STOCKDESK_HOME` in
  `~/.stockdesk/config.env`, then `~/.stockdesk`. The old fall-back to the repo folder is removed: an installed package
  has no repo, and nothing may be written inside the installed package (a test checks this). `.env` is no longer read.
- **`config.env`, written by `stockdesk init` with mode 0600.** Plain `KEY=VALUE`, parsed with the stdlib;
  environment variables win. `SEC_USER_AGENT` is never defaulted: missing means bad_input and no SEC request.
- **Config JSON: override or bundled, never merged.** `<home>/config/<name>.json` replaces the bundled copy whole;
  stderr says which one was used.
- **Absolute executable path in the generated template, and why.** Switch Console may start Claude Code sessions
  without the user's shell PATH, so a bare `stockdesk` can fail silently. `docs/TEMPLATES.md` (sandbox-quantum/switch,
  re-read at commit c40eed5) has no agent field for environment variables or a command path (Claude's
  `advanced_config` keys are tools, permissions, effort and the like), so `stockdesk template` writes
  `STOCKDESK_HOME=<home> <absolute stockdesk path>` into every tool call in the instructions, resolved at generation
  time. This also removes the `{python}` / `{stockdesk_home}` params that Switch Console 0.40.1 left as literal text.
  Cost: the file is machine-specific, so it is generated, not checked in, and must be regenerated after a reinstall
  or a move of the home.
- **Switch Console is not detected.** The Switch docs document no command or file to detect it by, so `doctor`
  reports a WARN with the install link instead of guessing.
- **`--bridge slack|mattermost` changes only the form's wording.** A bridge param's value is the display name of a
  connection on the server (`docs/TEMPLATES.md`), not a platform, so the param keeps no default and the deployer picks it.
- **Windows is untested.**

### News gate (built 2026-11-29)

- **What it is:** `move.py` labels SEC 8-K filings, classes each recent session (CONFIRMED, SHRUGGED, NO_NEWS_MOVE,
  QUIET, UNKNOWN) and sets the reversal gate. Thresholds fixed before testing: |z| ≥ 2 big, |z| < 1 no move, novelty
  window 5 sessions, gate 5 sessions.
- **Why a gate:** on 563 US large caps (1996–2017, adjusted prices, 184,965 8-K filings), switching the 5-day
  reversal signal off after a confirmed filing move improved it: paired t = 2.54 (2004–2017) and 3.31 (1996–2017).
  It did not significantly beat a heavy-volume gate (t = 1.57), but the volume gate stopped helping after 2004.
- **Tags:** `config/tags_8k.json`, generated from the approved `tags_8k.yaml` (its SHA-256 is recorded in the JSON).
  32 items, equal to the SEC's Form 8-K list. Approved by Karan Patel on 2026-11-29: 5.02 and 7.01 count as news; old codes
  7, 9 and 10 accepted but marked unverified. 7.01 was first tagged not news; it changed after the first live run, when
  NKE's Investor Day (new 2031 targets, -5.5% vs SPY on 3.25x volume) was filed only as 7.01. A pre-declared test of
  "7.01 always news" was no worse on any measure (gate vs old rule t = 1.09 for 2004-2017, 1.86 for 1996-2017). Every group is all-news or all-not-news.
  `move.py` refuses unapproved or inconsistent tags, and an untagged item code makes the gate unknown.
- **Timing:** EDGAR acceptance times are UTC (the after-close earnings peak moves with daylight saving). Converted to
  New York time; at or after 16:00 counts toward the next session. Half-day sessions are treated as full days.
- **Determinism:** one label per session by news weight, item order, acceptance time, then accession number.
  Matched the research labeller on 4,000 real filings with 0 mismatches (rechecked after the 7.01 change).
- **Not built, by decision:** event-type base rates (walk-forward sign hit 41.9%, worse than chance) and an
  earnings-ahead confidence cap (reversal was stronger before earnings, t = 3.0).
- **Disclosed differences from the test:** SPY instead of the equal-weight universe; SEC "recent" filings only
  (about the newest 1,000 filings; checked, and reported as unavailable if they do not cover the window).
- **Limits:** item codes cannot say what happened inside 8.01 (other events) or 5.02 (officers and directors).

### Known limitations

- **Banks and insurers are unsupported.** Their quarterly revenue uses tags `fund.py` does not read (JPM:
  `RevenuesNetOfInterestExpense`), so the freshness check returns revenue as no_data. Any other metric that is
  still fresh (JPM: net income, EPS) is still reported.
- **No partial-bar detection.** A bar from a session still trading can appear as the "last close". Run the desk
  outside US market hours.
- **No fiscal-quarter labels.** Quarters are named by their end date, not "Q1 FY27".
- **A derived Q4 may combine filings from different dates:** the fiscal year from the latest 10-K minus the nine
  months from an earlier 10-Q. Both inputs are cited.
- **Amended filings (10-K/A, 10-Q/A) are ignored**, so a restatement filed only as an amendment is missed.
- **EPS can show stale for a few weeks after the 10-K (no Q4 EPS).** After the annual filing the latest EPS is Q3's,
  and it can pass the 200-day freshness limit before the next 10-Q (for NKE: mid-September to early October).
- **Sentiment is unweighted.** No source tiers, no de-duplication, off-topic articles included (see Sentiment above).
  `news.py` returns no status per window and has no 14d/30d/90d windows or coverage threshold; the `not_measured`
  stances come from the sentiment agent's instructions, not from the tool.
- **Minor RSI/ATR drift from Wilder seeding:** the values move slightly with the lookback (ATR(14) for NKE: 1.241715
  on 1 year of bars, 1.241751 on 2 years).

### Not built

- A separate research mode or second chat.
- Per-user view preferences.
- Social media (X) ingestion. Future work: a social post would count only if a T3 outlet reports the same event within
  48 hours.
- Backtesting past verdicts.
- The Wispr Flow API (voice input is plain dictation into Slack).
- Percentage confidence scores.
- Any buy/sell or "good to buy" wording.
