#!/usr/bin/env python3
"""deals.py TICKER [--days 365] [--run RUN]

Deals and stakes from SEC EDGAR, for alerts and the company graph (CONTEXT section 8; SCENARIOS, "Large stake
bought"):
  stakes  Schedule 13D / 13G and their amendments in which the company is the subject (DECISIONS A27): each
          filing's SEC header (<accession>.hdr.sgml) is read once and cached, and only filings whose
          SUBJECT-COMPANY is this CIK count. A company that also files as a holder (JPM) lists its own 13G/13D
          about other companies in its submissions; those are left out. An unreadable header fails the call
          (source_unavailable), never a shorter count. The filer is named from the same header's FILED-BY
  deals   Form 8-K item 1.01 (material definitive agreement) and item 2.01 (completed acquisition or disposition),
          read through config/tags_8k.json by move.py (old item codes mapped there, never here)

One T1 event entry per filing, available_at = the SEC acceptance time, plus a count per kind derived from them.
No filings in the window is no_data (there is nothing to cite), never a zero.

UNVERIFIED:
  - that the subject company's submissions list Schedule 13D/13G filed by others (EDGAR's company page shows
    them; the submissions JSON is assumed to match it);
  - the form names after EDGAR's December 2024 switch to structured beneficial-ownership filings: both the
    "SC 13D" and "SCHEDULE 13D" spellings are accepted;
  - the header layout (SUBJECT-COMPANY / FILED-BY blocks with <CIK>) is confirmed live on JPM filings only.
"""
from __future__ import annotations

import re
import sys
from datetime import date, timedelta
from typing import Any, Sequence

from . import common, fund, move
from .common import ToolError

TOOL = "deals.py"
STAKE_FORMS = {
    "SC 13D": "13D", "SC 13D/A": "13D/A", "SC 13G": "13G", "SC 13G/A": "13G/A",
    "SCHEDULE 13D": "13D", "SCHEDULE 13D/A": "13D/A", "SCHEDULE 13G": "13G", "SCHEDULE 13G/A": "13G/A",
}
DEAL_ITEMS = {"1.01": "material definitive agreement", "2.01": "completed acquisition or disposition"}
MAX_DAYS = 1825
HEADER_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{accession}.hdr.sgml"
HEADER_TTL = 10 * 365 * 86400.0   # a filed header never changes: read once, then from the cache
_BLOCK = re.compile(r"<(SUBJECT-COMPANY|FILED-BY)>(.*?)</\1>", re.DOTALL)


def filing_header(cik: str, accession: str) -> dict[str, list[str]]:
    """{"subjects": [CIK], "filed_by": [name]} from a filing's SEC header. Unreadable or without a
    SUBJECT-COMPANY block: source_unavailable (whether the company is the subject cannot be told)."""
    url = HEADER_URL.format(cik=int(cik), acc=accession.replace("-", ""), accession=accession)
    try:
        text = common.http_get(url, sec=True, min_interval=fund.SEC_INTERVAL, ttl=HEADER_TTL).text
    except ToolError as exc:
        raise ToolError("source_unavailable", f"could not read the SEC header of {accession}: {exc.code}") from exc
    subjects, filers = [], []
    for kind, body in _BLOCK.findall(text):
        if kind == "SUBJECT-COMPANY":
            subjects += [c.zfill(10) for c in re.findall(r"<CIK>\s*(\d+)", body)]
        else:
            filers += [n.strip() for n in re.findall(r"<CONFORMED-NAME>([^\n<]+)", body)]
    if not subjects:
        raise ToolError("source_unavailable", f"the SEC header of {accession} names no subject company")
    return {"subjects": subjects, "filed_by": filers}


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
    cik, rows, sub_url, sec_at = move._filings(ticker, since=start)   # older-filings pages read when needed

    ids: list[str] = []
    found: list[dict[str, Any]] = []
    not_subject: list[str] = []
    by_kind: dict[str, list[str]] = {"stake": [], "deal": []}
    for row in sorted(rows, key=lambda r: (str(r["accepted"]), r["accession"])):
        accepted = common.sec_accepted_utc(row["accepted"])
        if accepted is None or accepted[:10] < start:
            continue
        kind = classify(row, tags)
        if kind is None:
            continue
        row_cik = row.get("cik") or cik
        filed_by: list[str] = []
        if kind[0] == "stake":   # DECISIONS A27: only filings about this company count
            header = filing_header(row_cik, row["accession"])
            if row_cik not in header["subjects"]:
                not_subject.append(row["accession"])
                continue
            filed_by = header["filed_by"]
        acc = row["accession"].replace("-", "")
        url = move.FILING_URL.format(cik=int(row.get("cik") or cik), acc=acc)
        entry = common.write_evidence(
            run, tool=TOOL, fact=f"{kind[1]} filed, {ticker} (accession {row['accession']})"
                                 + (f" by {', '.join(filed_by)}" if filed_by else ""),
            value=kind[1], unit="form", period=accepted[:10], source=f"SEC EDGAR submissions ({row['form']})",
            url=url, locator=f"accession {row['accession']}; accepted {row['accepted']} UTC"
                             + ("; subject company per the SEC header" if kind[0] == "stake" else ""),
            source_tier="T1", retrieved_at=sec_at, available_at=accepted)
        ids.append(entry["id"])
        by_kind[kind[0]].append(entry["id"])
        found.append({"id": entry["id"], "kind": kind[0], "what": kind[1], "form": row["form"],
                      "accession": row["accession"], "accepted": accepted, "url": url, "filed_by": filed_by})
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
            "not_subject": not_subject,
            "note": "Stakes are 13D/13G filings about this company (SEC header); filed_by names the holder. "
                    "not_subject lists 13D/13G the company filed about others, left out."}
    return run, ids, data


if __name__ == "__main__":
    sys.exit(common.run_cli(main))
