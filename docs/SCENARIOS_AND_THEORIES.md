# Scenarios and theories: how DOJI connects the dots

Simple version: **code finds events, a sourced map links them to your holdings, the AI proposes forward chains, code checks every link, and outcomes are scored.** Nothing here is ever shown as a prediction or as advice.

---

## 1. Scenario playbook (events that already happened)

Each scenario has four parts: **trigger** (what happened, with the source that proves it) → **who is affected** (the company, plus linked holdings) → **what to check** → **what to tell the user**.

| Scenario | Trigger (code) | Source tier |
|---|---|---|
| Large stake bought (> 5%) | Schedule 13D / 13G filed | T1 |
| Acquisition or disposal completed | 8-K item 2.01 | T1 |
| Material agreement | 8-K item 1.01 | T1 |
| Earnings released | 8-K item 2.02 | T1 |
| Executive change | 8-K item 5.02 | T1 |
| Investor day / Reg FD | 8-K item 7.01 (counts as news) | T1 |
| Big move with news behind it | News gate CONFIRMED (z ≥ 2 with a filing or news) | T1/T2 |
| Sector move | Stock vs sector ETF (Nifty IT for India) | T2 |
| Event at a linked company | Any trigger above at a node of your graph | T1–T4 |
| Factor news matching an exposure | News tagged with a factor that a linked company declared in its own filings | T3/T4 + T1 |

The playbook is a versioned file (`data/config/scenarios.json`). A new scenario is added only after: tag definition → validator → labelled test set → backtest when possible → owner approval. This is the "Tagging for Correct Aggregation" method.

## 2. Company map (graph)

- **Nodes:** company, listings, segments, regions, customers, suppliers, inputs and costs, subsidiaries and JVs, peers (stated and measured kept apart), indices, factors (weather, crops, energy, rates, FX, tariffs, regulation…), policies, countries, key people, calendar, source documents.
- **Links:** owns, listed_as, earns_from, sells_to, depends_on, competes_with, co_moves_with, member_of, sensitive_to, exposed_to, located_in, led_by.
- **Every link carries:** source (document + locator, or measurement window), as_of and available_at, expires, strength (value + unit, when known), and status (`approved`, `user_claim` or `measured`).
- **Maximum 2 hops** (X → Y → your stock). The second hop only goes through shared nodes.
- Unsourced links stay `unsourced` and can never support a claim. User-added links are `user_claim`.
- Built when a stock is added to the portfolio. Refreshed when a new 10-K, 10-Q or 13D/13G arrives.

## 3. Exposure tags (how "out of scope" topics like weather come in)

- Companies state their own exposures in **10-K Item 1A (risk factors)** and in segment and geographic data.
- An AI reads that text into a **fixed factor list** (versioned `data/config/factors.json`): factor, region, direction words, and the **exact quote**. Code rejects any tag whose quote is not found in the stored filing text.
- Result: `Y sensitive_to weather (region R)`, with the quote and filing as the source.
- DOJI does not need to understand weather in general. It only needs to know that **Y said weather matters to Y**.

## 4. Safety net (scenarios nobody listed)

**A big abnormal move (z ≥ Z_BIG) with no matching trigger always alerts: "big move, cause unexplained."** Unknown scenarios are never silent. These alerts feed the weekly learning loop (section 7).

## 5. Theories (connecting events forward)

**Example:** you hold X. X owns a large stake in Y. Y sells fertilizer. News: four days of non-stop rain, crops lost in region R.

1. **News tagged** (AI into fixed tags, quote checked): factor = weather and crop loss; region = R.
2. **Match (code):** factor and region match Y's exposure tag (Y 10-K Item 1A quote).
3. **Chain (code):** news → Y exposed (10-K) → X owns a stake in Y (13D / X 10-K) → X is n% of your portfolio. Each link is `sourced` or marked `assumption`.
4. **AI writes the theory:** the mechanism, **effects in both directions where plausible** (for example, less fertilizer applied this season vs replanting demand later), and what would confirm or refute it.
5. **Code labels and stores it:**

```json
{"id": "T-20261215-03", "holding": "X", "trigger": ["E301", "E302"],
 "chain": [{"from": "news", "to": "Y", "link": "sensitive_to", "source": "Y 10-K 2026 Item 1A", "status": "sourced"},
           {"from": "Y", "to": "X", "link": "owns", "source": "SC 13D 2026-03-02", "status": "sourced"}],
 "effects": [{"direction": "down", "mechanism": "lower application on flooded fields"},
             {"direction": "up", "mechanism": "replanting demand"}],
 "direction": "unclear", "impact": "not measured",
 "watch": ["Y vs sector ETF, 5 sessions", "Y 8-K or guidance", "regional crop report", "fertilizer price"],
 "window_days": 30, "status": "open"}
```

**Rules:**
- A theory never enters a verdict as a fact and never raises confidence.
- An assumption link is always visible as an assumption.
- A theory can only be created from a trigger in the ledger. No trigger, no theory.
- The direction is `unclear` unless every link is sourced and the chain type's scorecard supports a direction.

## 6. Scoring (the measured "training")

- When the window closes, code marks the theory **hit / miss / unclear** from its watch signals: abnormal return of the affected node vs its sector over the window, and any confirming filing.
- A **scorecard per chain type** (for example weather → agriculture → fertilizer, supplier hit → customer, or stake → owner) shows hits/total with the denominator.
- With fewer than 30 cases: "record: too few cases". Never ranked or used for direction.
- Chain types with a good record rank higher in alerts. Those with a bad record get flagged.

## 7. Weekly learning loop

1. Review the "unexplained" alerts and the missed theories.
2. Find the real cause. If it is a new kind of event or link, draft a new scenario, tag, factor or link type.
3. Validate it on labelled examples and backtest it when history exists.
4. Owner approves it, and it ships as a numbered version, so old results stay reproducible.

## 8. Several events at once

- Every chain is shown separately with its own sources. They are never merged into one story.
- They are ranked by move size (z) × portfolio exposure (weight × link strength when known).
- Conflicting signals are shown side by side.

## 9. Optional factor feeds (NOT BUILT; check terms first)

Government weather alerts (NOAA for the US, IMD for India), USDA crop progress reports, and commodity prices. Each one is added as a normal connector with a tier, cache and terms note.

## 10. Limits (state them in the product)

- A risk the company never disclosed is not linked automatically. The user can add it as a `user_claim`.
- Knock-on impact between companies is unmeasured until the peer-propagation test runs.
- Rare chains never reach 30 cases. They are shown as individual cases.
- India history is thin on free data.
