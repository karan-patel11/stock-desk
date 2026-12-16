# DOJI

**Every number cited. Every number checked in code.**

DOJI is a local, open-source equity research tool. You give it a US ticker; code fetches the facts from public
sources (SEC filings, daily prices, news metadata) and writes each one to an evidence ledger with its source, tier
and an ID such as `E12`. AI analysts argue the case using only those facts, and a code verifier checks every number
they cite against its entry, on value, fact and period, before anything reaches you. Missing or bad data comes back as
"no data", never as a guess. DOJI runs on your own machine with your own AI account, stores no credentials and sends
no telemetry. It is research only: directions are Bullish, Bearish or Neutral, and it never says buy, sell or hold
and never gives price targets.

> Research only, not financial advice.

## The crew and their lanes

| Who | Role | Lane |
|---|---|---|
| **Yoko** | Chief | Runs the debate, asks 0–3 follow-up questions, writes the verdict |
| **Theo** | Fundamentals | SEC filings and financials |
| **Iris** | Technicals | Price, volume and tested technical signals |
| **Remy** | News and events | News headlines and company events |
| **Jev** | Verifier | **Code only, not a model.** Checks every number, scans for advice wording, stamps PASS or FAIL |

In round 1 each analyst sees only its own lane's evidence. Agents never message each other: every step goes through
the controller as an event in the run's log.

## How a run works

1. **Fetch (code).** Seven connectors run in parallel: fundamentals, prices and technicals, news, the news gate
   (`move`), precedents, deals and stakes, and filing text. Every fact becomes an evidence entry. A connector still
   running when the fetch budget ends (20 s by default, `--fetch-budget`) is reported `partial` with what it has;
   nothing it finds later enters the run.
2. **Round 1.** Theo, Iris and Remy each get their own bundle and reply with typed claims (fact, event or analysis)
   and a stance for each horizon. Models have no tools: text in, text out.
3. **Verification (Jev, code).** Every fact claim must match its cited entry on value, fact family and period.
   Uncited numbers, numbers from memory and advice wording fail.
4. **Repair.** An analyst with failures gets one repair call. A failure that is not corrected stays on the record
   and lowers confidence; a claim with advice wording is never shown.
5. **Cross-checks.** When Remy cites news, code looks for a filing near that date (Theo's lane) and an abnormal price
   move on that date (Iris's lane). Yoko may then ask up to three questions; the answers are verified the same way.
6. **Verdict.** Yoko returns a direction and a one-line reason per horizon (short 1–4 weeks, medium 3–6 months,
   long 1–3 years) with proof IDs. Code checks that every proof exists and passed verification, sets the confidence
   (low, medium or high) by fixed rules the model cannot change, runs the advice scan and renders the card. If the
   verdict is invalid twice, the run fails closed: "Verdict could not be produced; evidence table attached."

Model calls are capped (14 per run, plus 3 for your own questions). The event log is the run's state, so a run that
stops can be resumed, and a finished run can be replayed offline from its recorded replies.

## Install

Python 3.11 or newer. Developed and tested on macOS; **Linux and Windows are untested.**

```bash
pipx install git+https://github.com/karan-patel11/doji
```

This installs two commands, `doji` and `stockdesk` (the same program; the Python package is still `stockdesk`).

| Command | What it does |
|---|---|
| `doji init` | Creates the data home (`~/.stockdesk`, or `STOCKDESK_HOME`) and `config.env`. Asks for the contact email SEC requires in every request's User-Agent |
| `doji doctor [--offline]` | Checks this machine's setup: one PASS / WARN / FAIL line per check, each with a fix. Also fails on any credential-shaped value in DOJI's files |
| `doji connect [--adapter ID] [--offline]` | Checks which AI accounts DOJI can use: `anthropic`, `openai-compatible` (OpenAI, a Gemini API key through its OpenAI-compatible endpoint, or a local Ollama) or `claude-code` (your own installed Claude Code) |
| `doji run TICKER --adapter ID --model NAME [--goal short\|medium\|long\|all] [--fetch-budget S]` | One research run. Progress goes to stderr, the verdict card to stdout |
| `doji run --resume RUN` | Continues an open run from its event log; recorded replies are reused, never asked again |
| `doji run --replay RUN` | Rebuilds a finished run offline from its recorded replies, with no AI account |

API keys are read from your environment for the length of the process (for example `ANTHROPIC_API_KEY` or
`OPENAI_API_KEY`) and are never written anywhere by DOJI. The single-source tools that the connectors are built on
can also be run on their own (`doji fund`, `tech`, `move`, `news`, `precedent`, `deals`, `filings`, `verify`,
`confidence`, `evidence-table`); `doji --help` lists them.

Not built yet: the local server with the Desk and Roundtable screens, the watch scheduler, portfolio import and
purge.

## Data sources and tiers

| Connector | Source | Tier |
|---|---|---|
| fund | SEC EDGAR companyfacts and submissions (12 quarters) | T1 |
| filings | SEC 10-K text: risk factors (Item 1A) and segments | T1 |
| deals | SEC Schedule 13D/13G and 8-K items 1.01 and 2.01 | T1 |
| precedent | SEC 8-K item 2.02 dates plus daily prices | T1 and T2 |
| move (news gate) | SEC 8-K filings plus daily prices | T1 and T2 |
| tech | Daily prices from Yahoo Finance through yfinance, an unofficial client | T2 |
| news | GDELT DOC 2.0 headline metadata | unrated |

Tiers run from T1 (regulatory filings) and T2 (market data) to T3 and T4 (news by publisher), with
`company_statement`, `unrated`, `user_supplied` and `excluded` beside them. Only T1–T4 can support a claim; a number
you type yourself is `user_supplied` and can never be a proof. A derived figure takes the weakest tier of its inputs.

**News is under evaluation.** News headlines are unrated until the proposed publisher tier list is approved, and
GDELT's reliability is being measured: a 100-trial test of the exact request a run sends is running now. The
connector table with every source's limits is in [`docs/CONTEXT.md` §8](docs/CONTEXT.md#8-data-and-connectors).

SEC requests carry your contact email and stay under SEC's 10-requests-per-second limit. Yahoo data is for personal
research only.

## Status

DOJI is being built in phases ([`docs/BUILD_PLAN.md`](docs/BUILD_PLAN.md)); [`docs/STATUS.md`](docs/STATUS.md) is
the current record.

- **Done:** B0 (consolidation), B1 (event log and run store), B2 (trust layer), B3 (connectors), B4 (AI adapters,
  `doji connect`, `doji doctor`).
- **B5, the run controller:** the offline gate passed with a scripted model. A run against a real model has not been
  done yet.
- **Tests:** 998 pass, offline, with recorded fixtures (`python -m pytest -q`).

## What is verified and what is not

| Verified | How |
|---|---|
| A full run gives the expected card, every event is valid against the event contract, and each analyst sees only its lane | Offline, scripted model |
| Kill and resume at every event after the fetch phase gives the same card; replay is byte-identical | Offline, scripted model |
| Planted instructions in a headline, advice from a model, numbers from memory and other lanes' IDs are caught | Offline, scripted model |
| Fault injection: 139 of 139 typed fact faults caught, with no false alarms on clean fixtures | Offline |
| No other provider's key reaches the Claude Code process; key shapes are redacted from errors and output | Offline, mocked transports |
| Precedent, deals and filings against live SEC data | NKE, AAPL, JPM and XOM, December 2026 |

| Not verified yet | |
|---|---|
| A run against a real model | Whether real models follow the reply formats, and how often a repair is needed, is unmeasured |
| Live runs of fund, tech, news and move inside the engine | Checked offline only |
| GDELT news | Refused every news request in the December timing runs; reliability test running |
| The 20 s fetch budget | Proposed from one day of timings |
| Filing-section finding beyond NKE, AAPL, JPM and XOM | Other 10-K layouts untested |
| Linux and Windows | Untested |

The full list is under UNVERIFIED in [`docs/BACKEND.md`](docs/BACKEND.md).

## License, trademarks and disclaimer

**License.** DOJI is licensed under the GNU Affero General Public License, version 3 only (`AGPL-3.0-only`).

**Trademarks.** DOJI and KAPS are names used by the project's owner. The license covers the code, not the names or
the crew art. SEC EDGAR, Yahoo Finance, GDELT, Anthropic, Claude, OpenAI, Gemini and Ollama belong to their owners;
DOJI is not affiliated with or endorsed by any of them.

**Disclaimer.** DOJI is a research tool, not an investment adviser, broker or signal service, and nothing it shows is
a recommendation to buy, sell or hold any security. It can be wrong, incomplete or out of date, and data from
third-party sources may contain errors. Check the sources yourself before you rely on anything. You are responsible
for your own decisions.

Research only, not financial advice.

## Origins

DOJI grew out of Stock Desk, an earlier version in which four AI agents ran the same evidence-first research inside a
Slack channel. Its evidence ledger, verifier and fixed confidence rules carried over; DOJI moves the desk onto your
own machine with a controller in code. The Stock Desk README is kept at
[`docs/legacy/stock-desk-readme.md`](docs/legacy/stock-desk-readme.md).
