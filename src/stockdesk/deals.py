#!/usr/bin/env python3
"""deals.py TICKER [--days 365] [--run RUN]

Deals and stakes from SEC EDGAR, for alerts and the company graph (CONTEXT section 8; SCENARIOS, "Large stake
bought"):
  stakes  Schedule 13D / 13G and their amendments in which the company is the subject
  deals   Form 8-K item 1.01 (material definitive agreement) and item 2.01 (completed acquisition or disposition),
          read through config/tags_8k.json by move.py (old item codes mapped there, never here)

One T1 event entry per filing, available_at = the SEC acceptance time, plus a count per kind derived from them.
No filings in the window is no_data (there is nothing to cite), never a zero.

UNVERIFIED:
  - that the subject company's submissions list Schedule 13D/13G filed by others (EDGAR's company page shows
    them; the submissions JSON is assumed to match it);
  - the form names after EDGAR's December 2024 switch to structured beneficial-ownership filings: both the
    "SC 13D" and "SCHEDULE 13D" spellings are accepted;
  - the filer of a 13D/13G is not named here: that needs the filing index (a later fetch).
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from typing import Any, Sequence

from . import common, move
from .common import ToolError

TOOL = "deals.py"
STAKE_FORMS = {
    "SC 13D": "13D", "SC 13D/A": "13D/A", "SC 13G": "13G", "SC 13G/A": "13G/A",
    "SCHEDULE 13D": "13D", "SCHEDULE 13D/A": "13D/A", "SCHEDULE 13G": "13G", "SCHEDULE 13G/A": "13G/A",
}
DEAL_ITEMS = {"1.01": "material definitive agreement", "2.01": "completed acquisition or disposition"}
MAX_DAYS = 1825


def classify(row: dict[str, Any], tags: dict[str, Any]) -> tuple[str, str] | None:
    """(kind, what) for a stake or deal filing, else None."""
    form = str(row.get("form") or "").strip().upper()
    if form in STAKE_FORMS:
        return "stake", f"Schedule {STAKE_FORMS[form]}"
    if form == "8-K":
        label = move.label_filing(row.get("items"), tags)
        hits = [code for code in (label or {}).get("codes", []) if code in DEAL_ITEMS]
        if hits:
            return "deal", "8-K item " + ", ".join(f"{c} ({DEAL_ITEMS[c]})" for c in hits)
    return None


def main(argv: Sequence[str], today: date | None = None) -> tuple[str | None, list[str], dict[str, Any]]:
    parser = common.ContractParser(prog="deals.py", description="Schedule 13D/13G stakes and 8-K deal items from SEC.")
    parser.add_argument("ticker")
    parser.add_argument("--days", type=int, default=365, help=f"look-back window, 1-{MAX_DAYS} days")
    common.add_run_argument(parser)
    args = parser.parse_args(list(argv))
    ticker = common.normalize_ticker(args.ticker)
    if not 1 <= args.days <= MAX_DAYS:
        raise ToolError("bad_input", f"--days must be between 1 and {MAX_DAYS}")
    run = common.resolve_run(args.run)
    common.user_agent(required=True)
    start = ((today or common.utc_now().date()) - timedelta(days=args.days)).isoformat()

    tags = move.load_tags()
    cik, rows, sub_url, sec_at = move._filings(ticker)
    oldest = min((str(r["accepted"])[:10] for r in rows if r["accepted"]), default="")
    if len(rows) >= 1000 and oldest > start:
        raise ToolError("no_data", f"SEC recent filings reach back only to {oldest}, not to {start}")

    ids: list[str] = []
    found: list[dict[str, Any]] = []
    by_kind: dict[str, list[str]] = {"stake": [], "deal": []}
    for row in sorted(rows, key=lambda r: (str(r["accepted"]), r["accession"])):
        accepted = common.sec_accepted_utc(row["accepted"])
        if accepted is None or accepted[:10] < start:
            continue
        kind = classify(row, tags)
        if kind is None:
            continue
        acc = row["accession"].replace("-", "")
        url = move.FILING_URL.format(cik=int(cik), acc=acc)
        entry = common.write_evidence(
            run, tool=TOOL, fact=f"{kind[1]} filed, {ticker} (accession {row['accession']})",
            value=kind[1], unit="form", period=accepted[:10], source=f"SEC EDGAR submissions ({row['form']})",
            url=url, locator=f"accession {row['accession']}; accepted {row['accepted']} UTC",
            source_tier="T1", retrieved_at=sec_at, available_at=accepted)
        ids.append(entry["id"])
        by_kind[kind[0]].append(entry["id"])
        found.append({"id": entry["id"], "kind": kind[0], "what": kind[1], "form": row["form"],
                      "accession": row["accession"], "accepted": accepted, "url": url})
    if not found:
        raise ToolError("no_data", f"no Schedule 13D/13G or 8-K item 1.01/2.01 filings for {ticker} since {start}")

    counts: dict[str, Any] = {}
    for kind, parents in by_kind.items():
        if not parents:
            counts[kind] = None   # nothing to count from: shown as "none found", never as a figure
            continue
        entry = common.write_evidence(
            run, tool=TOOL, fact=f"{'Stake' if kind == 'stake' else 'Deal'} filings, {ticker}, since {start}",
            value=len(parents), unit="count", period=f"{start}/{found[-1]['accepted'][:10]}",
            source="Derived by deals.py from ledger entries", url=sub_url, locator="count of the filings listed",
            derived_from=parents, retrieved_at=sec_at)
        ids.append(entry["id"])
        counts[kind] = {"id": entry["id"], "value": len(parents)}

    data = {"ticker": ticker, "cik": cik, "since": start, "filings": found, "counts": counts,
            "note": "The 13D/13G filer is not named here; open the filing to see who holds the stake."}
    return run, ids, data


if __name__ == "__main__":
    sys.exit(common.run_cli(main))
