# DOJI: complete context

Version 1.0 · 15 Dec 2026 · Owner: Karan Patel, doing business as KAPS
Status labels: **DECIDED** (locked) · **ASSUMED** (recommended default, owner may change) · **PROPOSED** (design, not yet approved) · **UNVERIFIED** (believed true, confirm before relying on it) · **NOT BUILT**

---

## 1. Product

- **Name:** DOJI by KAPS (formerly Stock Desk). DECIDED; the owner is firm on the name. Trademark clearance has not been done, so that risk is the owner's.
- **What it is:** a research desk on your own computer. You pick a stock. Code fetches every number from public sources. Four AI analysts discuss it, and a code verifier checks every number. You get a verdict card for three horizons, with every number traceable to its source.
- **Who it is for:** analysts and serious investors who value fundamental, technical and news research. Not people looking for stock tips. ASSUMED (from the 7 Dec decision; it replaces the 26 Nov "learners" wording).
- **What it is not:** an advisor, a signal service, a broker or a trading tool.
- **Licence and price:** free and open source, installed by the user.
- **Competitor:** Bullpen.sh is also a local app that uses your own AI account. DOJI's difference is that every number is checked by code (value, fact and period), it fails closed, confidence comes from rules rather than the model, the analysts are cross-examined, and no credentials are stored.

### What you get from DOJI (user-facing promise; research outcomes only, never returns)
- Know **why** a stock moved, with the filing or news behind it. Or an honest "unexplained".
- Click any number to see exactly where it came from.
- A three-horizon view (short 1–4 weeks, medium 3–6 months, long 1–3 years), argued by specialists and checked by code.
- Your portfolio watched on your schedule, with alerts when something material changes, including knock-on effects between linked companies.
- Theories that connect events forward ("rain → crops → fertilizer → your holding"), clearly labelled as unconfirmed, then tracked.
- A journal of every verdict, so you can see how past calls aged.

---

## 2. Owner constraints (DECIDED)
- Zero cost to the owner: no servers, no paid APIs, no hosting, no paying for users' AI usage.
- **No credential storage** anywhere (section 13).
- Local only, single user, single machine. macOS and Linux; Windows is "untested".
- Zero telemetry.
- Few dependencies; tests run offline.
- No brokerage, bank, email-inbox or drive connections, ever. DOJI never moves money.

---

## 3. Surfaces

| Surface | What it is | Status |
|---|---|---|
| **Desk** | A sharp terminal: search, portfolio, charts, why-it-moved, alerts, theories, graph, journal, sector distribution. No characters. Customizable grid. | NOT BUILT (contract exists) |
| **Roundtable** | Immersive 3D room. The crew sits at a round table and runs the research live. Glass panels on top: run rail, log, evidence, question box. Conversation view only. | Frontend v0 built on Karan's Mac (2D), not on GitHub. 3D NOT BUILT |
| **CLI** | `doji ...` commands; streams the same events as text. | Partly built (`stockdesk` tools) |
| Desktop app | Wraps Desk and Roundtable, adds a menu-bar icon for autorun and native notifications. | NOT BUILT (packaging phase) |
| Slack, MCP server | Later (v1.1, v1.2) | NOT BUILT |
| Switch template | Hackathon version, kept as a legacy option | Built, legacy |

Both screens render **only** from the backend: run events (Roundtable) and Desk API calls. The screens never decide anything.

---

## 4. The crew and their lanes

| Character | Role id (in events) | Lane | Notes |
|---|---|---|---|
| **Yoko** | `chief` | Runs the debate, asks 0–3 questions, writes the verdict JSON | Standing; DESK CHIEF pin; no bull or bear imagery |
| **Theo** | `fundamental` | Filings and financials (SEC) | Seated |
| **Iris** | `technical` | Price, volume and tested technical signals | Seated |
| **Remy** | `news` | News and events (replaces "sentiment"; D1) | Seated |
| **Jev** | `controller` (verification events) | **Code only.** Verifier: checks every number, scans for advice wording, stamps PASS/FAIL | Machine auditor: visor tick/cross, clipboard, stamp |

Crew art is Karan's own (made with ChatGPT; the PNGs carry its C2PA content credentials), stored in a local folder on the owner's Mac (outside the repo).

**Lane rules (DECIDED 14 Dec):**
- Each analyst sees only its own evidence in round 1.
- **Cross-checks via Yoko:** when Remy cites news, code checks for a filing near that date (Theo's lane) and an abnormal price move on that date (Iris's lane). The results go into verification events and into Yoko's context.
- **Redirects:** an analyst asked something outside its lane answers `Redirect: <role>`, and code re-routes the question.
- **You can ask any agent directly.** What you type is an unverified claim: numbers become `user_supplied` evidence, which the agent re-checks and which can never be a proof.

---

## 5. How a run works (Roundtable)

```
created → fetching → round1 → verify1 → round2 → verify2 → verdict → done
side states: paused_user · paused_rate_limited · failed · aborted
```
1. **Start:** you give a ticker and a goal. Code validates the ticker (SEC ticker map), creates run id `r-YYYYMMDD-NN` and writes `run_started` **before** replying (first event under 200 ms).
2. **Fetch (code, in parallel):** fundamentals, prices and technicals, news, the news gate (`move`) and precedents from 8-K filings. Every fact becomes an evidence entry with a source, tier, period and `available_at`. **Time budget (A31, 20 s proposed):** a connector still running at the end is reported `partial` with what it has, keeps filling the cache in the background, and never blocks the run; nothing it finds later enters the run. The run's as-of time is the end of the fetch phase.
3. **Round 1 (three AI calls in parallel):** Theo, Iris and Remy each get only their own bundle. Each replies with **typed claims** (fact / event / analysis; C1) plus a stance per horizon. Code renders their prose.
4. **Verify (Jev, code):** every fact claim must match its cited entry on value, fact family **and** period. Undeclared numbers fail. Advice words fail. Each failing analyst gets **one** repair call.
5. **Cross-checks:** Remy's news against filings and the price move (section 4).
6. **Round 2:** Yoko returns 0–3 questions as JSON. At least one is required when the primaries disagree on the headline horizon. Code validates and routes them (in parallel), then verifies the answers. Round 2 passes cited claims, never another analyst's stance. A stance change without new evidence is `unsupported_shift`, and confidence uses the round-1 stance.
7. **Verdict:** Yoko returns JSON (direction and a one-line why per horizon, 3 proof IDs, structured flip conditions, disagreement). Code checks the schema, checks that the proofs exist, are PASS-verified and are not user-supplied, computes confidence by rule (section 7), runs the advice scan and renders the card. If the output is invalid, retry once, then fail closed: "Verdict could not be produced; evidence table attached."
8. **Done:** `run_finished` with calls, tokens, cost (when reported) and timings.

**Budget (ASSUMED, from the 27 Nov design):** 14 AI calls = 8 core + a shared repair pool of 5 + 1 reserved verdict retry. At most one repair per analyst per round. **Your questions use a separate pool of 3.** Two rounds maximum. A token cap per call. A kill switch.

**Commands at any time:** ask `<agent>: <question>`, explain `E12`, pause, resume, verdict now (only after the first verification), kill. They are handled at the next step boundary; kill is immediate.

**Rate limits:** pause, show "rate limited", and auto-resume once if the wait is under 2 minutes. Data fetched more than 24 h earlier is stale and is re-fetched before a verdict.

**Resume and replay:** the event log is the state. After a restart the run continues from its last event. Replaying recorded model outputs reproduces the same card offline.

---

## 6. Trust layer (code the model cannot change)
- **Evidence ledger:** `evidence/<run>/E<n>.json`, immutable. Fields: id, run, tool, fact, value, unit, period, derived_from, source, source_tier, url, locator, retrieved_at, **available_at** (for look-ahead checks).
- **Source tiers:** T1 regulatory filings · T2 market data · T3 original reporting · T4 syndicated · company_statement · unrated · **user_supplied** · excluded. Only T1–T4 can support a claim; user_supplied never can.
- **Verifier:** value with unit normalization and rounding tolerance, plus **fact binding** (the declared fact family equals the entry's family) and **period binding** (the declared period overlaps the entry's period). Typed failure reasons: off_small, off_large, unit_swap, wrong_fact, wrong_period, missing_id, uncited, advice.
- **Look-ahead guard:** the bundler and verifier reject any entry whose `available_at` is after the run's as-of time.
- **Advice scan:** on everything user-facing.
- **Hallucination controls:** a `cause` claim must cite a computed attribution, otherwise "unexplained". A `link` claim must cite a graph link ID. Every named entity must be in the bundle's alias list or the graph. Event claims carry an exact quote checked against the stored text.

---

## 7. Confidence (code rules; ASSUMED v2 from the 27 Nov design)
- Role weight by horizon: Theo is primary for medium and long; Iris is primary for short and medium; Remy can only **lower** confidence, on every horizon.
- If a primary has no data: **CAP** confidence. If Remy has thin coverage: **KEEP**.
- If all primaries have no data: "Not enough evidence" (no direction shown).
- If Yoko's direction differs from the code consensus: confidence is low.
- Agreement counts only across independent evidence types, never twice (D4).
- Precedents with n < 30 are shown as cases and **never raise** confidence (D3).
- Uncorrected citation failures lower confidence. Labels are low, medium or high, never percentages.

---

## 8. Data and connectors

| Connector | Source | Tier | Notes |
|---|---|---|---|
| fund | SEC companyfacts + submissions | T1 | 12 quarters; Q4 derived as FY minus 9M (EPS never derived) |
| tech | Yahoo via yfinance | T2 | Unofficial, personal-use terms (D8). 2 years of daily bars |
| news | GDELT DOC 2.0 (metadata) | T3/T4 by domain (`config/publisher_tiers.json`, applied once approved; unrated until then) | 1 request per 5.5 s; about 3-month window; **tone is not a signal** (D2) |
| move (news gate) | SEC 8-K + prices | T1/T2 | Built (`feat/news-gate`, merged). See section 9 |
| precedent | 8-K item 2.02 dates + prices | T1/T2 | Earnings dates from SEC, not the model. UTC → New York with a 16:00 cutoff |
| deals and stakes | Schedule 13D/13G; 8-K items 1.01, 2.01 | T1 | Built in B3 (`deals`); the 13D/13G filer is not named yet; feeds alerts and the graph |
| filing text | 10-K Item 1A (risk factors), segments | T1 | Built in B3 (`filings`): stored under `<home>/filings/`, sha256 in the entry; feeds exposure tags (SCENARIOS doc) |
| factor feeds (optional) | Weather alerts (NOAA, IMD), USDA crop progress, commodity prices | T1/T2 | NOT BUILT; terms and limits UNVERIFIED |

Sector benchmark: overrides, then SIC ranges, else "no sector benchmark" (A25). Successor issuers follow sourced links in `config/cik_predecessors.json`, else "history under predecessor issuer" (A26). Stakes count only filings where the company is the subject, from each filing's SEC header (A27).

Rules: SEC requests send `SEC_USER_AGENT` (from env or config; never hard-coded), well under 10 requests per second. Cache per connector TTL. Typed errors: no_data, source_unavailable, bad_input, rate_limited. Connectors run in parallel within their rate limits.

---

## 9. "Why is it moving?" and the news gate (the desk's prime question)
- `stockdesk move TICKER` (on `feat/news-gate`, 384 tests, not pushed).
- **z** = excess return vs SPY ÷ the prior 20-day standard deviation. **Z_BIG = 2, Z_SMALL = 1**, novelty 5 sessions, gate 5 sessions.
- **Gate states:** CONFIRMED · SHRUGGED · NO_NEWS_MOVE · QUIET · UNKNOWN. Fails closed.
- 8-K tags from `tags_8k` v2 (approved 29 Nov): 5.02 counts as news, and since 30 Nov 7.01 also counts as news. Deterministic labels; label hash `d250e7d24df9d629288443911882fa1ec7ff95d922e8e0d4e99a4464dcb368c4` (spec frozen as v1, D6).
- **Timing fix:** SEC acceptance times are UTC. Convert to America/New_York with a 16:00 cutoff (17% of filings had been on the wrong day).
- **Research results (reference, not product claims):** the filings gate improves the reversal signal (paired t = 2.54 for 2004–2017, 3.31 for 1996–2017), but is not significantly better than a volume gate. Event-type base rates fail walk-forward, so they are never quoted.
- The Desk "why" panel shows market, sector and company parts, the gate, the label (explained, coincident or unexplained), the trail and a checklist.

---

## 10. Desk (terminal)
- **Search bar:** tickers and company names (SEC map), holdings, past runs and verdicts, evidence IDs, and commands ("run NKE", "why AAPL").
- **Custom layout:** panels snap into a fixed grid and can be dragged, moved, resized, hidden or restored. Presets: Overview, Trader, Research. Saved locally.
- **Panels:** portfolio · chart (with filing and verdict markers) · why-it-moved · alerts · theories · stock graph · journal · sector distribution · run launcher · status (AI account, data sources, scheduler).
- **Portfolio arithmetic in code:** weights, drift from target, exposure by sector, net beta, and leverage for leveraged and inverse ETFs.
- **Requested, NOT DESIGNED:** hedging views and trading/investing style profiles. They are listed so they aren't lost. Design them after v1.
- **Obsidian notes:** per-stock and portfolio notes exported as Markdown with links, so the vault is a view. The structured store stays the source of truth. NOT BUILT.

## 11. Portfolio settings
- **Holdings:** ticker, quantity or weight, optional cost basis, type (stock, ETF, leveraged ETF, inverse ETF), market (US, or India later).
- **Entry:** manual or CSV import. No brokerage link, ever.
- **Targets:** target weight per holding and a drift band. Benchmark: SPY (US) or Nifty (India, later).
- **Per holding:** horizon and style tag.
- **Alerts:** sensitivity (Z threshold), quiet hours, which alert kinds are on.
- **Autorun schedule and digest settings** (sections 12 and 13).
- Stored in `~/.stockdesk/portfolio.json` (user-editable). The loader rejects credential-shaped keys.

## 12. Tracking and autorun
- **Schedules the user sets:** market open, market close, every N hours during the session, set times, or manual only.
- **Two tiers:**
  - **Watch check (code only, zero AI calls), every scheduled tick:** new filings (8-K items, 13D/13G, 10-Q/10-K), price move vs threshold, news-gate state change, indicator state change, events at linked graph nodes, factor news matching exposure tags.
  - **Full review (crew run)** only on material change: new period, restatement, flip condition met, key event, indicator state change, price move > 2 × ATR14 × √days, or the maximum interval (14, 30 or 90 days by horizon). Quota guard: **5 full reviews per day** by default.
- **Alerts:** kinds `filing · move · gate · stake · deal · linked · theory · drift · review`; severity high, mid or low. Every alert has sources.
- **Runs while DOJI is running** (menu-bar app). Ticks missed during sleep run once on wake, not once per missed tick.

## 13. Daily digest
- **Contents:** holdings' changes, alerts, verdict and theory updates, and major market moves (indices and sector ETFs), all sourced.
- **Delivery (ASSUMED, C6):** in-app plus a desktop notification at a time you choose (default).
- **Optional email:** sent from your machine through **your own** mail account. Settings come from env vars at launch (`DOJI_SMTP_HOST`, `DOJI_SMTP_PORT`, `DOJI_SMTP_USER`, `DOJI_SMTP_PASSWORD`, `DOJI_DIGEST_TO`), for example via a password manager (`op run -- doji serve`). Nothing is saved. If the vars are missing, the screen says "email not configured". No DOJI mail server.

## 14. Scenarios and theories
See `docs/SCENARIOS_AND_THEORIES.md`. In short:
- a scenario playbook (trigger, who is affected, what to check);
- a sourced company map, at most 2 hops;
- detection by code;
- a safety net: a big unexplained move always alerts;
- impact claimed only when measured;
- **theories** connect events forward. The AI proposes the chain, code checks each link (sourced or marked "assumption") and labels it a theory with a watch list, and the result is scored hit, miss or unclear. Scorecards build up by chain type.

## 15. AI accounts (adapters)

| Adapter | Covers | Notes |
|---|---|---|
| `claude-code` | Claude Pro/Max via the user's own installed, unmodified `claude` CLI | `-p --output-format json --tools "" --disallowedTools "*" --strict-mcp-config --no-session-persistence --max-turns 1 --system-prompt`. Empty temp cwd, minimal env; `ANTHROPIC_API_KEY` only with the explicit opt-in (A28). JSON fields UNVERIFIED. One process per call, so slower (measure it) |
| `anthropic` | Anthropic API key | Lowest latency; keep-alive session |
| `openai-compatible` | OpenAI key, Gemini free key (OpenAI-compatible endpoint, UNVERIFIED), Ollama | Models listed from the provider |
| `scripted` | Tests, replay, demo | Offline |

- **Default route:** chosen after measuring (C5). One model for all roles in v1.
- **Provider terms:** no "Log in with Claude/ChatGPT/Google" buttons. Never touch vendor tokens. No vendor names or logos in the product name or logo. Gemini subscription sign-in is not allowed for third parties; use a free API key. Ask Anthropic to confirm a free open-source tool may launch the user's Claude Code before release.

## 16. Latency (Karan's priority; targets to measure)
- First event under 200 ms after `POST /api/runs`. Engine overhead under 50 ms per step (excluding network and model time).
- Everything parallel that can be: connectors, analysts, repairs, round-2 answers.
- Keep-alive HTTP sessions. Compact bundles (no URLs or locators in prompts). A warm cache makes the second fetch near-instant.
- Events reach the stream with no polling delay (SQLite WAL plus in-process wake-up).
- Frontend: Desk interactive in under 2 s, Roundtable 3D in under 3 s, 60 fps, and nothing visual ever waits on the engine.
- Report p50/p95 per step and per run from 15 real runs per adapter.
- **Open:** a 15th event type for token streaming (speech bubble typing), which improves perceived speed. Decide at the frontend phase.

## 17. Experience ("surreal", fast)
- **Roundtable:** a real 3D room (Three.js, vendored locally) with depth, lighting and slow camera drift. The crew are 2D cutouts seated at the table (ASSUMED; no 3D models exist). The speaker is lit and glass panels float on top.
- **Desk:** crisp terminal. Premium motion, no clutter. Smooth transitions to and from Roundtable.
- **Brand:** forest `#0E3B2C`, gold `#C5A059`, alabaster `#F8F6F1`, charcoal `#0B1D16`. App surfaces `#111212` and `#1B1C1C`. In-app seal: gold or gray on dark only.
- Accessibility: text contrast ≥ 4.5:1, keyboard navigation, reduced-motion mode.

## 18. Security
- Server binds 127.0.0.1 on a random port. Per-launch token (`<meta name="stockdesk-token">` → `X-Stockdesk-Token`). Host and Origin checks, no CORS, strict CSP, no third-party scripts or fonts.
- Redaction of key-shaped strings and of env values named `*_KEY`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD` (A29). Provider errors are sanitized.
- Tests: canary leak scan (0 hits), planted-instruction suite, trap suite (missing data, sector move with no filing, ambiguous ticker, late news, injection headline, fact the model knows but the bundle lacks), 403 tests, fault injection including wrong_fact and wrong_period.
- An outside security review before calling it 1.0.

## 19. Storage (`~/.stockdesk`)
`config.env` (SEC contact only) · `evidence/<run>/` · `stockdesk.db` (runs, events, verdicts, alerts, theories, graph, exposures) · `portfolio.json` · `schedules.json` · `layout.json` · `digest.json` · `cache/`. Credentials: **nowhere**. `doji purge` deletes run data.

## 20. Markets
- **US:** v1.
- **India:** a separate pack, designed but NOT BUILT. Routing by ticker suffix (`.NS` NSE, `.BO` BSE, plain = US). Free and legal sources only (no scraping NSE or BSE). ISIN is the join key. BSE disseminated time is the time of record, with a 15:30 IST cutoff. IT-sector check against Nifty IT, an ADR link register (INFY.NS ↔ INFY), and an overnight US-listing signal. Thresholds D7.

## 21. Legal
- Research only. A disclaimer on every card. SEBI and US registration questions must be answered before any public launch.
- Yahoo and Kaggle data: personal research only. Nothing public until a licensed price source or a legal review (D8).
- SEC fair-access rules. GDELT terms.

## 22. Current state: what exists and where

| Item | Where | State |
|---|---|---|
| Repo | github.com/karan-patel11/stock-desk, `main` (16 Nov) | 361 tests pass |
| News gate (`move.py`, `tags_8k.json`) | Karan's Mac, branch `feat/news-gate` | 384 tests; **not pushed** |
| Roundtable frontend v0 (`web/spaces*`, 14-type contract) | Karan's Mac | Not on GitHub |
| Engine drafts (events, adapters, trust) | `doji-engine-draft.patch` | Compiles; **untested**. `trust.py` text-matching fact binding is superseded by typed claims (C1); keep the event log and adapters |
| Research scripts and 8-K data | Local research folder on the owner's Mac (outside the repo) | `run_recheck.sh` reproduces the results |
| Crew art | Local folder on the owner's Mac (outside the repo) | Ready |
| Logo kit | `doji-brand-kit-fixed.zip` | Wing seam fixed; open: name clearance, lettering font, native Figma file, favicon gap, 3 brand-rule choices |
| Design docs | claude.ai project "Stock Desk" | See the source index below |

## 23. Glossary
- **Evidence entry (E-id):** one fact fetched or derived by code, stored immutably with its source.
- **Typed claim:** an analyst statement declared as fact, event or analysis. Facts declare value, unit, fact family, period and cite.
- **Fail closed:** say "no data" or "unexplained" rather than guess.
- **Blackboard:** the append-only event log every participant writes to.
- **Watch check:** a code-only scheduled check (zero AI calls).
- **Theory:** a forward chain of links, each sourced or marked as an assumption, with a watch list and a scored outcome.
- **Horizon:** short 1–4 weeks · medium 3–6 months · long 1–3 years.

## 24. Source documents (claude.ai project "Stock Desk")
`system-design-context-2026-11-26` · `agent-design-2026-11-27` (+ artifact UeyWBv9Zv2cJ1VtN7J9Bz5) · `spaces-2026-12-14` · `desk-terminal-2026-12-14` · `app-and-auth-plan-2026-11-25` · `record-2026-11-28-30/00–11` · `doji-logo-kit-instructions-2026-12-15` · `doji-brand-kit-review-2026-12-15` · `doji-backend-build-prompt-2026-12-15` (superseded by this doc set).
