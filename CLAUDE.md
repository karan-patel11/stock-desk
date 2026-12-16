# CLAUDE.md: DOJI by KAPS

You are building **DOJI**, a local-first equity research desk (formerly "Stock Desk"). Read this file first, every session.

## Read in this order
1. `docs/CONTEXT.md`: what DOJI is and how it works (the single source of truth).
2. `docs/DECISIONS.md`: what is decided, what is assumed, and what is still open.
3. `docs/BUILD_PLAN.md`: phases, gates and acceptance checks. Work only on the current phase.
4. `docs/SCENARIOS_AND_THEORIES.md`: how DOJI detects events and connects them forward.
5. `docs/contracts/EVENTS.md` and `docs/contracts/DESK_API.md`: the interfaces the frontend depends on.

If code, a real API or a provider's terms contradict these files: **stop and ask Karan. Do not guess.**

## Non-negotiable rules
1. **No number without evidence.** Every number shown comes from code and carries an evidence ID (E12). Models never compute or recall numbers.
2. **Fail closed.** Missing or bad data returns "no data", "unexplained" or a typed error. Never fill gaps.
3. **Research, not advice.** No buy/sell/hold, no price targets, no "will rise". Directions are only Bullish, Bearish or Neutral. Every verdict ends with "Research only, not financial advice."
4. **No credentials stored, ever.** No keychain, file, database, log, URL or error text. Keys come from env vars or a per-session paste kept in memory.
   Exception (Karan, 15 Dec 2026): DOJI code never writes, reads or stores credentials. User-run launcher scripts in scripts/ may read a secret the user stored in their own Keychain or password manager, and pass it to DOJI only as an env var for that process. No DOJI code calls the Keychain.
5. **Code decides, the model writes.** Caps, verification, confidence, routing, alerts, scheduling and advice scans are plain code.
6. **The controller is the only path between agents.** Agents never message each other directly; everything is an event.
7. **Models have no tools.** Text in, text out. All data is fetched by code before a model speaks.
8. **Few dependencies.** Python: stdlib, requests, pandas, yfinance, pytest. Frontend: plain HTML/CSS/JS plus vendored Three.js (Roundtable only). Ask before adding anything else.
9. **Tests run offline** with recorded fixtures. A live check is a separate, opt-in script.
10. **Local only, zero telemetry, zero cost to the owner.** Outbound calls go only to the data sources and the AI provider the user chose.

## How to work
- One phase at a time (`docs/BUILD_PLAN.md`). A phase ends only when its gate passes. Report the test count at every gate.
- Small commits, each with tests. Author: `Claude (DOJI build)`. Never commit keys, emails or personal paths.
- Ask before every push. Before asking, scan for keys, tokens, emails and personal paths and show the results.
- Python package stays `stockdesk` until Karan approves the rename. The `doji` command is an alias of `stockdesk`.
- Home folder: `~/.stockdesk` (`STOCKDESK_HOME` overrides it). Accept `DOJI_HOME` as an alias.
- Mark anything you could not confirm as **UNVERIFIED** in code comments and in `docs/BACKEND.md`.
- Measure latency; don't claim it. Every model call and step records its duration.

## Commands (target)
```
doji init | doctor | connect
doji run TICKER [--goal short|medium|long|all] --adapter ID --model NAME
doji serve [--open]            # local server for Desk + Roundtable
doji watch                     # scheduler only (also runs inside serve)
doji portfolio import FILE.csv | show
doji purge [--run ID | --all]
python -m pytest -q            # must pass offline
```
