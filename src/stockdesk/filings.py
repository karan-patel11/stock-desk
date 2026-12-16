#!/usr/bin/env python3
"""filings.py TICKER [--run RUN]

The latest 10-K's own words, stored for exposure tagging (SCENARIOS doc; DECISIONS T5: exposure tags come from the
company's filings with exact quotes):
  item_1a   Item 1A, Risk Factors
  segments  the segment note (segment information / segment reporting), when one can be found

Each part is stored as plain text under <home>/filings/<CIK>/<accession>/<part>.txt and gets one T1 entry
(available_at = the 10-K's SEC acceptance time) whose locator carries the text's sha256, so a quote can later be
checked against exactly what was read (quote_in). Item 1A not found is no_data; segments not found is listed in
data.unavailable.

How a section is found (UNVERIFIED beyond the filers checked live: NKE, AAPL and JPM 10-Ks, each copied as
synthetic HTML in the tests): the document's text is taken with html.parser.
- Item 1A: a start is a line holding only the heading ("ITEM 1A. RISK FACTORS", optionally split over two lines or
  followed by a page number), so a cross-reference sentence such as "see Item 1A. Risk Factors, for ..." never
  starts the section. The end is the next "Item 1B", "Item 1C" or "Item 2" heading line. The longest candidate wins
  (the table of contents gives short ones). Page furniture at the very end (a "Table of Contents" link, a
  "FORM 10-K 23" footer, a bare page number, a "Parts I and II", "Financial Table of Contents" or "Notes to consolidated
  financial statements" running header) is trimmed.
- segments: the segment note in the financial statements. A start is a heading line naming segment information,
  segment reporting, reportable segments, business segments or segments and related information that is either labelled as a note ("NOTE 15 — SEGMENT INFORMATION",
  "15. Segment Information") or comes after the Item 8 heading. A segment heading before Item 8 (MD&A's pointer,
  "SEGMENT INFORMATION / See Note 15 ...") is never the note. Labelled notes are preferred; the end is the next
  note or item heading, or the auditor's or management's internal-control report that follows the last note.
"""
from __future__ import annotations

import re
import sys
from datetime import timedelta
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Sequence

from . import common, fund, move
from .common import ToolError

TOOL = "filings.py"
DOC_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
TENK_LOOKBACK_DAYS = 800    # a 10-K is due every year; two years and a bit always holds the latest one
FILING_TTL = 30 * 86400.0   # a filed document never changes
MIN_SECTION = 2000          # characters; anything shorter is a table-of-contents line, not the section
MAX_SECTION = 400_000
_DASH = r"[\s.\-–—:]*"
ITEM_1A = re.compile(r"^[ \t]*item\s*1a" + _DASH + r"risk\s+factors[ \t.]*(?:\d{1,3}[ \t]*)?$",
                     re.IGNORECASE | re.MULTILINE)
ITEM_1A_END = re.compile(r"^[ \t]*item\s*(?:1b|1c|2)\b[^\n]{0,80}$", re.IGNORECASE | re.MULTILINE)
ITEM_8 = re.compile(r"^[ \t]*item\s*8\b[^\n]{0,80}$", re.IGNORECASE | re.MULTILINE)
SEGMENTS = re.compile(r"\b(?:segment\s+information|segment\s+reporting|reportable\s+segments|business\s+segments?|"
                      r"segments\s+and\s+related\s+information)\b",
                      re.IGNORECASE)
NOTE_LABEL = re.compile(r"^[ \t]*(?:note\s+\d{1,2}\b|\d{1,2}\.[ \t])", re.IGNORECASE)
FURNITURE = re.compile(r"^(?:(?:financial\s+)?table\s+of\s+contents|.{0,40}\bform\s+10-k\b.{0,10}|page\s+\d+|\d{1,3}|"
                       r"parts?\s+[IV]{1,4}(?:\s*(?:,|and|&)\s*[IV]{1,4})*|"
                       r"notes\s+to\s+(?:the\s+)?consolidated\s+financial\s+statements)$", re.IGNORECASE)
ITEM_ANY = re.compile(r"\n\s*item\s*\d{1,2}[a-c]?\b" + _DASH, re.IGNORECASE)
# Item 8 sections that follow the last note in some filers (AAPL 2026: two auditor's reports, then Item 9)
NOTES_END = re.compile(r"^[ \t]*(?:report\s+of\s+independent\s+registered\s+public\s+accounting\s+firm|"
                       r"management['’]s\s+report\s+on\s+internal\s+control)\b[^\n]{0,60}$", re.IGNORECASE | re.MULTILINE)
NOTE_HEADING = re.compile(r"\n\s*(?:note\s+\d+|\d{1,2}\.\s+[A-Z][A-Za-z ,&]{3,60}\n)", re.IGNORECASE)
_BLOCK = {"p", "div", "br", "tr", "li", "table", "h1", "h2", "h3", "h4", "h5", "h6", "section", "td"}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _trim(text: str, start: int, end: int) -> int:
    """Move end back past trailing page furniture lines (Table of Contents links, 10-K footers, page numbers)."""
    while end > start:
        line_start = text.rfind("\n", start, end - 1) + 1
        line = text[line_start:end].strip()
        if line and not FURNITURE.match(line):
            break
        end = line_start if line_start > start else start
    return end


def _longest(text: str, starts: list[re.Match], end_at) -> tuple[int, int] | None:
    best = None
    for start in starts:
        end = end_at(start.end())
        if end is None:
            continue
        end = _trim(text, start.start(), end)
        if best is None or end - start.start() > best[1] - best[0]:
            best = (start.start(), end)
    if best is None or best[1] - best[0] < MIN_SECTION:
        return None
    return best[0], min(best[1], best[0] + MAX_SECTION)


def item_1a(text: str) -> tuple[int, int] | None:
    def end_at(pos: int) -> int | None:
        match = ITEM_1A_END.search(text, pos)
        return match.start() if match else None
    span = _longest(text, list(ITEM_1A.finditer(text)), end_at)
    if span is None:
        return None
    start = span[0] + len(text[span[0]:span[1]]) - len(text[span[0]:span[1]].lstrip())   # the heading line itself
    return start, span[1]


def _heading_line(text: str, match: re.Match) -> bool:
    """A heading is a short line of its own; a mention inside a paragraph is not a section start."""
    start = text.rfind("\n", 0, match.start()) + 1
    end = text.find("\n", match.end())
    return len(text[start:end if end != -1 else len(text)].strip()) <= 100


def _line_start(text: str, pos: int) -> int:
    return text.rfind("\n", 0, pos) + 1


def segments(text: str) -> tuple[int, int] | None:
    def end_at(pos: int) -> int | None:
        stops = [m.start() for m in (NOTE_HEADING.search(text, pos), ITEM_ANY.search(text, pos),
                                     NOTES_END.search(text, pos)) if m]
        return min(stops) if stops else min(len(text), pos + 60_000)

    def item8_section(m: re.Match) -> bool:   # the real Item 8 heading, not its table-of-contents line
        nxt = ITEM_ANY.search(text, m.end())
        return (nxt.start() if nxt else len(text)) - m.start() >= MIN_SECTION
    item8 = [m.start() for m in ITEM_8.finditer(text) if item8_section(m)]
    statements = item8[-1] if item8 else None
    labelled, after_item8 = [], []
    for m in SEGMENTS.finditer(text):
        if not _heading_line(text, m):
            continue
        line = _line_start(text, m.start())
        prior = _line_start(text, max(line - 1, 0))   # "Note 15" on its own line, the title on the next
        if NOTE_LABEL.match(text[line:m.start()]) or (text[prior:line].strip() and
                                                       NOTE_LABEL.match(text[prior:line]) and
                                                       len(text[prior:line].strip()) <= 12):
            labelled.append(m)
        elif statements is not None and m.start() > statements:
            after_item8.append(m)
    span = _longest(text, labelled, end_at) or _longest(text, after_item8, end_at)
    if span is None:
        return None
    return _line_start(text, span[0]), span[1]   # include the note label on the heading line


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("’", "'").replace("“", '"').replace("”", '"')).strip().lower()


def quote_in(stored: str, quote: str) -> bool:
    """True when the quote appears in the stored text (whitespace, case and curly quotes ignored)."""
    quote = _norm(quote)
    return len(quote) >= 12 and quote in _norm(stored)


def store_root() -> Path:
    return common.home() / "filings"


def read_part(cik: str, accession: str, part: str) -> str:
    path = store_root() / cik / accession / f"{part}.txt"
    if not path.is_file():
        raise ToolError("no_data", f"no stored {part} for accession {accession}")
    return path.read_text(encoding="utf-8")


def main(argv: Sequence[str]) -> tuple[str | None, list[str], dict[str, Any]]:
    parser = common.ContractParser(prog="filings.py", description="10-K Item 1A and segment text, stored.")
    parser.add_argument("ticker")
    common.add_run_argument(parser)
    args = parser.parse_args(list(argv))
    ticker = common.normalize_ticker(args.ticker)
    run = common.resolve_run(args.run)
    common.user_agent(required=True)

    since = (common.utc_now().date() - timedelta(days=TENK_LOOKBACK_DAYS)).isoformat()
    cik, rows, _sub_url, _sec_at = move._filings(ticker, since=since)   # older pages only if recent has no 10-K span
    tenk = sorted((r for r in rows if r["form"] == "10-K" and r["accepted"] and r.get("primary_doc")),
                  key=lambda r: (str(r["accepted"]), r["accession"]))
    if not tenk:
        raise ToolError("no_data", f"no 10-K with a primary document in {ticker}'s SEC recent filings")
    row = tenk[-1]
    accepted = common.sec_accepted_utc(row["accepted"])
    acc = row["accession"].replace("-", "")
    cik = row.get("cik") or cik   # a predecessor issuer's 10-K lives under its own CIK (DECISIONS A26)
    url = DOC_URL.format(cik=int(cik), acc=acc, doc=row["primary_doc"])
    result = common.http_get(url, sec=True, min_interval=fund.SEC_INTERVAL, ttl=FILING_TTL)
    text = html_text(result.text)

    ids: list[str] = []
    parts: dict[str, Any] = {}
    unavailable: list[dict[str, str]] = []
    folder = store_root() / cik / row["accession"]
    for part, finder, label in (("item_1a", item_1a, "Item 1A (Risk Factors)"),
                                ("segments", segments, "segment note")):
        span = finder(text)
        if span is None:
            if part == "item_1a":
                raise ToolError("no_data", f"could not find Item 1A (Risk Factors) in {ticker}'s 10-K {row['accession']}")
            unavailable.append({"part": part, "reason": "no segment note heading found"})
            continue
        body = text[span[0]:span[1]].strip()
        digest = sha256(body.encode("utf-8")).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        common.write_atomic(folder / f"{part}.txt", body)
        stored = f"filings/{cik}/{row['accession']}/{part}.txt"
        entry = common.write_evidence(
            run, tool=TOOL, fact=f"10-K {label} text, {ticker} (report date {row.get('report_date') or 'unknown'})",
            value=stored, unit="document", period=row.get("report_date") or accepted[:10],
            source="SEC EDGAR 10-K primary document", url=url,
            locator=(f"filed under predecessor CIK {cik} (link: reorganization filing {row['via']}); "
                     if row.get("via") else "") + f"accession {row['accession']}; characters {span[0]}..{span[1]} of the document text; "
                    f"{len(body)} characters; sha256 {digest}",
            source_tier="T1", retrieved_at=result.fetched_at, available_at=accepted)
        ids.append(entry["id"])
        parts[part] = {"id": entry["id"], "path": stored, "characters": len(body), "sha256": digest}

    data = {"ticker": ticker, "cik": cik, "accession": row["accession"], "accepted": accepted, "url": url,
            "parts": parts, "unavailable": unavailable, "from_cache": result.from_cache,
            "note": "Stored text is the 10-K as filed; quote it exactly (filings.quote_in checks a quote)."}
    return run, ids, data


if __name__ == "__main__":
    sys.exit(common.run_cli(main))
