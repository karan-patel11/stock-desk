# Desk API contract (terminal)

The Desk shows what these calls return. It computes nothing except layout. Every figure comes from the evidence ledger or from code arithmetic on it. A failed call shows "could not load" for that panel; nothing is filled in.

All calls: same origin, JSON, header `X-Stockdesk-Token`. `404` means "no data" and is shown as such. Writes use `PUT` or `POST` and return the saved object.

## Market and research

| Call | Returns |
|---|---|
| `GET /api/search?q=` | `{results:[{kind: ticker\|holding\|run\|verdict\|evidence\|command, id, label, sub}]}`. Under 50 ms from a local index (SEC ticker map, holdings, runs, verdicts) |
| `GET /api/bars?ticker=&range=1y` | `{ticker, index, source, bars:[{time, open, high, low, close, volume}], index_bars:[{time, close}], events:[{time, kind: filing\|verdict\|alert, label, text}]}` |
| `GET /api/why?ticker=` | `{session, move, z, parts:{market, sector\|null, company}, gate, label: explained\|coincident\|unexplained, summary, trail:[{time, kind, tier, text, ev, used}], checks:[[question, pass\|fail\|unknown, note]]}` or 404 |
| `GET /api/graph?ticker=` | `{nodes:[{id, label, group}], links:[{id, from, to, type, status: approved\|measured\|user_claim\|unsourced, source, as_of}]}` or 404 |
| `GET /api/theories?status=` | `[{id, holding, trigger[E ids], chain[{from, to, link, source, status}], effects[{direction, mechanism}], direction, impact, watch[], window_days, status: open\|hit\|miss\|unclear, opened, closed}]` |
| `GET /api/scorecard` | `[{chain_type, hits, total, note}]` ("too few cases" when total < 30) |
| `GET /api/journal` | `[{date, run_id, ticker, horizon, direction, confidence, check, result: open\|hit\|miss}]` |

## Portfolio

| Call | Returns |
|---|---|
| `GET /api/portfolio` | `{as_of, source, positions:[{ticker, name, kind: stock\|etf\|etf_lev\|etf_inv, market, sector, weight, target, drift, beta, lev, last, day, gate, z, verdict:{date, headline, direction, confidence}\|null, held}], totals:{net_beta, gross_lev}}` |
| `GET /api/sectors` | `{as_of, basis: weight, sectors:[{sector, weight, target\|null, drift\|null, holdings[]}], unknown:[tickers]}` |
| `GET/PUT /api/portfolio/settings` | `{holdings:[{ticker, qty\|null, weight\|null, cost_basis\|null, kind, market, target\|null, horizon, style}], drift_band, benchmark, alert:{z_threshold, quiet_hours:[start, end], kinds:[]}}` |
| `POST /api/portfolio/import` | Body: CSV text (`ticker,qty,weight,cost_basis,kind,target,horizon`) → `{imported, rejected:[{row, reason}]}` |

Server rules: `sector: null` when no sector series exists (never filled from the market move). An unknown ticker is rejected, not guessed. Leveraged and inverse ETFs need `lev` from the user or a curated config, never inferred from the name.

## Tracking, alerts, digest

| Call | Returns |
|---|---|
| `GET/PUT /api/schedules` | `{enabled, ticks:[{kind: open\|close\|every_n_hours\|at, value}], full_review_cap_per_day, max_interval_days:{short:14, medium:30, long:90}}` |
| `GET /api/alerts?since=` | `[{id, ts, ticker, kind: filing\|move\|gate\|stake\|deal\|linked\|theory\|drift\|review, sev: high\|mid\|low, text, sources[E ids], chain[]?, read}]` |
| `GET /api/alerts/stream` | NDJSON of new alerts (live) |
| `POST /api/alerts/{id}/read` | `{ok: true}` |
| `GET /api/digest/latest` | `{date, sections:[{title, items:[{text, sources[]}]}]}` |
| `GET/PUT /api/digest/settings` | `{time, notify: true, email: {enabled, configured: bool}}`. `configured` reflects env vars at launch. Credentials are never accepted by this API |

## App

| Call | Returns |
|---|---|
| `GET/PUT /api/layout` | `{version, preset: overview\|trader\|research\|custom, grid:{cols, rows}, slots:[{panel, x, y, w, h, hidden}]}`. Fixed grid; the server checks for overlaps |
| `GET /api/status` | `{adapters:[{id, installed, signed_in, key_present, models_ok}], connectors:[{id, last_ok, last_error}], scheduler:{enabled, next_tick, last_tick}, version}` |

India: every call returns "not connected" for `.NS`/`.BO` tickers until the India pack is approved.
