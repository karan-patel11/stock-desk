#!/usr/bin/env python3
"""move.py TICKER [--sessions 10] [--run RUN]

Did the stock really move, did news reach the market, and should the short-term reversal view be used?

For each of the last N sessions:
  z      = company-specific move: (log return - SPY log return) / its sd over the prior 20 sessions
  filing = SEC 8-K filings, labelled by config/tags_8k.json (approved tags; every rule lives there):
           acceptance time converted from UTC to New York time, at or after the 16:00 close -> next session,
           one label per session by a fixed order (news weight, item order, acceptance time, items)
  state  = CONFIRMED     new news filing and |z| >= 2
           SHRUGGED      new news filing and |z| < 1
           NO_NEWS_MOVE  no news filing (not even a repeat) and |z| >= 2
           QUIET         anything else
           A news filing is "new" unless another news filing reached the market in the previous 5 sessions.
  gate   = off if any CONFIRMED session in the last 5 sessions, else on. Unknown if SEC data is unavailable.
           Tested on 563 US large caps: after a confirmed filing move the 5-day reversal signal fails
           (IC -0.042, 2004-2017), and switching it off improves the signal (paired t = 2.54; 1996-2017 t = 3.31).
  rev5   = -(5-session company-specific log return) / (prior-20-session sd x sqrt 5). Meaningful only when the
           gate is on; it is a weak signal (IC 0.013 in 2004-2017), never a forecast on its own.

Differences from the tested version, disclosed: the benchmark is SPY (the test used the equal-weight universe),
and filings older than SEC's "recent" block are read from its older-filings pages when the window needs them.
"""
from __future__ import annotations

import json
import math
import re
import sys
from datetime import date, datetime
from typing import Any, Sequence
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import common, fund
from .common import ToolError

TOOL = "move.py"
BENCH = "SPY"
PRICE_SOURCE = "Yahoo Finance via yfinance (unofficial, disclosed): daily bars, adjusted"
SEC_SOURCE = "SEC EDGAR submissions (Form 8-K index)"
Z_BIG, Z_SMALL, NOVELTY, GATE = 2.0, 1.0, 5, 5
RANK = {"high": 3, "medium": 2, "low": 1, "none": 0}
FILING_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/"


# ---------------- tags ----------------

def load_tags() -> dict[str, Any]:
    """Load and validate the approved tags. Any problem is bad_input: labels are never guessed."""
    tags = common.load_config("tags_8k.json")
    items = tags.get("items", {})
    problems = []
    if not tags.get("approved_by"):
        problems.append("tags are not approved (approved_by is empty)")
    if sorted(items) != sorted(tags.get("official_items", [])):
        problems.append("items differ from the SEC's official Form 8-K list")
    news_by_group: dict[str, set] = {}
    for code, t in items.items():
        if t.get("news_weight") not in RANK or not isinstance(t.get("counts_as_news"), bool):
            problems.append(f"item {code} has an invalid news_weight or counts_as_news")
            continue
        news_by_group.setdefault(t.get("group"), set()).add(t["counts_as_news"])
    problems += [f"group {g} mixes news and non-news items" for g, s in news_by_group.items() if len(s) > 1]
    if problems:
        raise ToolError("bad_input", "config/tags_8k.json: " + "; ".join(problems))
    tags["_old"] = {o: code for code, t in items.items() for o in t.get("old_codes", [])}
    tags["_order"] = {code: i for i, code in enumerate(items)}
    return tags


def label_filing(item_text: str, tags: dict[str, Any]) -> dict[str, Any] | None:
    """The filing's deciding item and whether it is news. None if it has no recognised item."""
    items, old, order = tags["items"], tags["_old"], tags["_order"]
    raw = [c.strip() for c in str(item_text or "").replace(",", ";").split(";") if c.strip()]
    unknown = [c for c in raw if c not in items and c not in old]
    if unknown:
        raise ToolError("bad_input", f"8-K item code(s) {unknown} have no tag in config/tags_8k.json")
    codes = sorted({old.get(c, c) for c in raw})
    if not codes:
        return None
    best = sorted(codes, key=lambda c: (-RANK[items[c]["news_weight"]], order[c], c))[0]
    return {"label": best, "group": items[best]["group"], "weight": items[best]["news_weight"],
            "is_news": any(items[c]["counts_as_news"] for c in codes), "codes": codes}


def reaction_session(accepted_utc: str, sessions: list[str], tags: dict[str, Any]) -> tuple[str | None, str]:
    """(session the market first saw the filing, or None if after the last session in the data; New York time)."""
    timing = tags["timing"]
    stamp = datetime.strptime(accepted_utc.replace("Z", "").split(".")[0], "%Y-%m-%dT%H:%M:%S")
    local = stamp.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(timing["market_timezone"]))
    hh, mm = map(int, timing["close"].split(":"))
    day = local.strftime("%Y-%m-%d")
    after_close = local.hour * 60 + local.minute >= hh * 60 + mm
    for s in sessions:
        if s > day or (s == day and not after_close):
            return s, local.strftime("%Y-%m-%d %H:%M %Z")
    return None, local.strftime("%Y-%m-%d %H:%M %Z")


# ---------------- tool ----------------

SUBMISSIONS_PAGE_URL = "https://data.sec.gov/submissions/{name}"
_PAGE_NAME = re.compile(r"^CIK\d{10}-submissions-\d{3}\.json$")
PAGE_TTL = 86400.0   # an older-filings page only changes when SEC re-splits the history


def _rows(columns: Any, where: str) -> list[dict[str, Any]]:
    """Filing rows from SEC's column layout (the "recent" block and every older-filings page use it)."""
    if not isinstance(columns, dict):
        raise ToolError("source_unavailable", f"SEC submissions: {where} is not a filing table")
    forms = columns.get("form", [])
    cols = {k: columns.get(k, []) for k in ("acceptanceDateTime", "items", "accessionNumber")}
    if not isinstance(forms, list) or any(not isinstance(v, list) or len(v) != len(forms) for v in cols.values()):
        raise ToolError("source_unavailable", f"SEC submissions: {where} filing columns have different lengths")
    blank = [""] * len(forms)
    extra = {k: columns.get(k) for k in ("primaryDocument", "filingDate", "reportDate")}
    extra = {k: v if isinstance(v, list) and len(v) == len(forms) else blank for k, v in extra.items()}
    return [{"form": forms[i], "accepted": cols["acceptanceDateTime"][i], "items": cols["items"][i],
             "accession": cols["accessionNumber"][i], "primary_doc": extra["primaryDocument"][i],
             "filed": extra["filingDate"][i], "report_date": extra["reportDate"][i]} for i in range(len(forms))]


def _day(row: dict[str, Any]) -> str:
    return str(row.get("accepted") or row.get("filed") or "")[:10]


SUCCESSION_FORMS = {"8-K12B", "8-K12B/A", "8-K12G3", "8-K12G3/A"}   # a successor issuer's first registration
MAX_LINK_HOPS = 3


predecessor_link = fund.predecessor_link   # lives in fund.py (move imports fund, not the reverse)


def _cik_rows(cik: str, since: str | None) -> tuple[list[dict[str, Any]], str, str]:
    """One CIK's filing rows (each tagged with that CIK), its submissions URL and fetch time. With `since`, older-filings
    pages are read until the rows reach it; an unreadable page fails the call (source_unavailable)."""
    url = fund.SUBMISSIONS_URL.format(cik=cik)
    result = common.http_get(url, sec=True, min_interval=fund.SEC_INTERVAL, ttl=3600)
    try:
        block = json.loads(result.text)["filings"]
        recent = block["recent"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise ToolError("source_unavailable", "SEC submissions: no filings.recent block") from exc
    rows = _rows(recent, "filings.recent")
    oldest = min((_day(r) for r in rows if _day(r)), default="")
    if since is not None and not (rows and oldest <= since):
        pages = block.get("files") or []
        if not isinstance(pages, list):
            raise ToolError("source_unavailable", "SEC submissions: filings.files is not a list")
        for page in sorted(pages, key=lambda p: str(p.get("filingTo", "")) if isinstance(p, dict) else "", reverse=True):
            if (not isinstance(page, dict) or not _PAGE_NAME.match(str(page.get("name", "")))
                    or not common.DATE_RE.match(str(page.get("filingTo", "")))):
                raise ToolError("source_unavailable", f"SEC submissions: unexpected older-filings entry {page!r}"[:300])
            if page["filingTo"] < since:
                continue   # every filing on this page is older than needed
            older = common.http_get(SUBMISSIONS_PAGE_URL.format(name=page["name"]), sec=True,
                                    min_interval=fund.SEC_INTERVAL, ttl=PAGE_TTL)
            try:
                columns = json.loads(older.text)
            except json.JSONDecodeError as exc:
                raise ToolError("source_unavailable", f"SEC submissions page {page['name']}: not JSON") from exc
            rows += _rows(columns, page["name"])
    for r in rows:
        r["cik"] = cik
    return rows, url, result.fetched_at


def _filings(ticker: str, since: str | None = None) -> tuple[str, list[dict[str, Any]], str, str]:
    """(CIK, filing rows, the submissions URL, fetched_at). Shared by move, precedent, deals and filings so the SEC
    submissions document is read in one place. Every row carries the CIK it was filed under ("cik"); build URLs from
    the row's CIK, never the ticker's.

    SEC lists about the newest 1,000 filings under filings.recent and the rest in older-filings pages
    (filings.files: name, filingFrom, filingTo). With `since` (YYYY-MM-DD), every page that holds a filing on or
    after `since` is read too, so the rows reach back to `since` or to the start of the company's history. A page
    that cannot be read fails the call (source_unavailable): rows that silently stop short are never returned.
    Without `since` only the recent block is read.

    Successor issuers (DECISIONS A26): when the rows start after `since` and config/cik_predecessors.json links the
    CIK to a predecessor, the predecessor's filings before the link's effective date are added (rows tagged "via" with
    the reorganization filing's accession), following up to MAX_LINK_HOPS links. With no link, a record that starts
    with an 8-K12B/8-K12G3 after `since` fails as no_data "history under predecessor issuer", never a short list."""
    cik, _title = fund.resolve_cik(ticker)
    rows, url, fetched_at = _cik_rows(cik, since)
    if since is None:
        return cik, rows, url, fetched_at
    current, hops, cutoff = cik, 0, None
    while True:
        part = [r for r in rows if r["cik"] == current]
        oldest = min((_day(r) for r in part if _day(r)), default="")
        if part and oldest <= since:
            break
        link = predecessor_link(current)
        if link is None:
            succession = sorted(_day(r) for r in part if str(r.get("form", "")).upper() in SUCCESSION_FORMS)
            if succession:
                raise ToolError("no_data", f"history under predecessor issuer: {ticker}'s SEC record (CIK {current}) "
                                           f"starts with a successor registration ({succession[0]}), so filings "
                                           f"before then are under an earlier CIK; add a sourced link to "
                                           "config/cik_predecessors.json (DECISIONS A26)")
            break
        hops += 1
        if hops > MAX_LINK_HOPS:
            raise ToolError("bad_input", f"config/cik_predecessors.json: more than {MAX_LINK_HOPS} links from CIK {cik}")
        cutoff = link["effective"] if cutoff is None else min(cutoff, link["effective"])
        older, _u, _f = _cik_rows(link["predecessor"], since)
        for r in older:
            r["via"] = link["accession"]
        rows += [r for r in older if _day(r) and _day(r) < cutoff]
        current = link["predecessor"]
    return cik, rows, url, fetched_at


def main(argv: Sequence[str], today: date | None = None) -> tuple[str | None, list[str], dict[str, Any]]:
    parser = common.ContractParser(prog="move.py", description="Abnormal moves, 8-K news and the reversal gate.")
    parser.add_argument("ticker")
    parser.add_argument("--sessions", type=int, default=10, help="sessions to report (5-60, default 10)")
    common.add_run_argument(parser)
    args = parser.parse_args(list(argv))
    ticker = common.normalize_ticker(args.ticker)
    if not 5 <= args.sessions <= 60:
        raise ToolError("bad_input", "--sessions must be between 5 and 60")
    run = common.resolve_run(args.run)
    tags = load_tags()

    stock, stock_at = common.fetch_prices(ticker, period="6mo", auto_adjust=True)
    bench, _ = common.fetch_prices(BENCH, period="6mo", auto_adjust=True)
    frame = pd.DataFrame({"close": stock["Close"], "volume": stock["Volume"], "bench": bench["Close"]}).dropna()
    frame = frame.sort_index()
    if len(frame) < 27 + args.sessions:
        raise ToolError("no_data", f"need {27 + args.sessions} sessions shared by {ticker} and {BENCH}, have {len(frame)}")
    last = str(frame.index[-1])
    today_text = (today or common.utc_now().date()).isoformat()
    max_stale = int(common.env("STOCKDESK_MAX_STALE_DAYS", "7") or 7)
    age = (datetime.strptime(today_text, "%Y-%m-%d") - datetime.strptime(last, "%Y-%m-%d")).days
    if age > max_stale:
        raise ToolError("source_unavailable", f"latest bar for {ticker} is {last}, {age} days old; refusing stale data")

    x = np.log(frame["close"]).diff() - np.log(frame["bench"]).diff()
    sd = x.rolling(20).std().shift(1)
    z = x / sd
    rvol = frame["volume"] / frame["volume"].shift(1).rolling(20).median()
    sessions = [str(d) for d in frame.index]
    window = sessions[-args.sessions:]
    history = sessions[-(args.sessions + NOVELTY):]
    price_url = f"https://finance.yahoo.com/quote/{ticker}/history/"

    ids: list[str] = []
    unavailable: list[dict[str, str]] = []

    def ev(**kw) -> str:
        entry = common.write_evidence(run, tool=TOOL, retrieved_at=kw.pop("retrieved_at", stock_at), **kw)
        ids.append(entry["id"])
        return entry["id"]

    # ---- filings ----
    sec_ok, filings, pending, sec_url = True, [], [], ""
    try:
        cik, rows, sec_url, sec_at = _filings(ticker, since=history[0])
        for r in rows:
            if r["form"] != "8-K" or not r["accepted"]:
                continue
            session, local = reaction_session(r["accepted"], sessions, tags)
            if session is not None and session < history[0]:
                continue
            lab = label_filing(r["items"], tags)
            if lab is None:
                continue
            item = {**r, **lab, "session": session, "accepted_local": local}
            (filings if session is not None else pending).append(item)
    except ToolError as exc:
        sec_ok = False
        unavailable.append({"metric": "filings", "reason": f"{exc.code}: {exc.detail}; reversal gate unknown"})

    order = tags["_order"]
    filings.sort(key=lambda f: (f["session"], -RANK[f["weight"]], order[f["label"]], f["accepted"], f["accession"]))
    filing_ids: dict[str, list[str]] = {}
    for f in filings + pending:
        acc = f["accession"].replace("-", "")
        fid = ev(fact=f"8-K {f['accession']} ({ticker}): items {';'.join(f['codes'])}; "
                      f"label {f['group']} ({'news' if f['is_news'] else 'not news'})",
                 value=f["group"], unit="label", period=f["session"] or "after the last session",
                 source=SEC_SOURCE, url=FILING_URL.format(cik=int(f.get("cik") or cik), acc=acc),
                 locator=f"accepted {f['accepted_local']} (SEC stamp {f['accepted']} UTC); 16:00 New York cutoff; "
                         f"tags approved by {tags['approved_by']}",
                 retrieved_at=sec_at, source_tier="T1", available_at=common.sec_accepted_utc(f["accepted"]))
        f["id"] = fid
        if f["session"]:
            filing_ids.setdefault(f["session"], []).append(fid)

    news_days = {f["session"] for f in filings if f["is_news"]}

    # ---- states ----
    table, state_ids, confirmed = [], {}, []
    for s in window:
        i = sessions.index(s)
        zi, xi, si = z.iloc[i], x.iloc[i], sd.iloc[i]
        if not (math.isfinite(zi) and math.isfinite(si)):
            unavailable.append({"metric": f"move {s}", "reason": "not enough prior sessions"})
            continue
        prior = set(sessions[max(0, i - NOVELTY):i])
        raw = s in news_days
        new = raw and not (prior & news_days)
        if not sec_ok:
            state = "UNKNOWN" if abs(zi) >= Z_BIG else "QUIET"   # a big move with unknown news cannot be classed
        elif new and abs(zi) >= Z_BIG:
            state = "CONFIRMED"
        elif new and abs(zi) < Z_SMALL:
            state = "SHRUGGED"
        elif not raw and abs(zi) >= Z_BIG:
            state = "NO_NEWS_MOVE"
        else:
            state = "QUIET"
        row = {"session": s, "excess_return_pct": round(float(xi) * 100, 3), "z": round(float(zi), 2),
               "volume_ratio": round(float(rvol.iloc[i]), 2) if math.isfinite(rvol.iloc[i]) else None,
               "state": state, "filings": [{"id": f["id"], "accession": f["accession"], "group": f["group"],
                                            "is_news": f["is_news"]} for f in filings if f["session"] == s]}
        if state not in ("QUIET",) or s == last:
            zid = ev(fact=f"Company-specific move vs {BENCH} on {s} ({ticker})", value=round(float(zi), 4), unit="sd",
                     period=s, source=PRICE_SOURCE, url=price_url,
                     locator=f"excess log return {float(xi):.5f} / prior-20-session sd {float(si):.5f}; adjusted closes",
                     source_tier="T2", available_at=common.bar_available_at(s, stock_at))
            sid = ev(fact=f"News state on {s} ({ticker})", value=state, unit="state", period=s,
                     source="move.py rule on SEC 8-K labels and the move", url=sec_url or price_url,
                     locator=f"CONFIRMED: new news filing and |z|>={Z_BIG}; SHRUGGED: new news filing and |z|<{Z_SMALL}; "
                             f"NO_NEWS_MOVE: no news filing and |z|>={Z_BIG}; new = no news filing in the prior {NOVELTY} sessions",
                     derived_from=[zid] + filing_ids.get(s, []))
            row["z_id"], row["state_id"] = zid, sid
            state_ids[s] = sid
            if state == "CONFIRMED":
                confirmed.append(s)
        table.append(row)

    # ---- gate and rev5 ----
    gate_sessions = sessions[-GATE:]
    gate_parents = [state_ids[s] for s in gate_sessions if s in state_ids]
    if not sec_ok:
        gate = {"value": "unknown", "reason": "SEC filings unavailable; do not use the reversal view"}
    elif not gate_parents:
        gate = {"value": "unknown", "reason": "no measurable session in the gate window"}
        unavailable.append({"metric": "gate", "reason": gate["reason"]})
    else:
        hits = [s for s in confirmed if s in gate_sessions]
        value = "off" if hits else "on"
        parents = gate_parents
        gid = ev(fact=f"Reversal gate, last {GATE} sessions ({ticker})", value=value, unit="gate",
                 period=f"{gate_sessions[0]}/{gate_sessions[-1]}", source="move.py rule", url=sec_url,
                 locator=f"off if any CONFIRMED session in the last {GATE} sessions ({', '.join(hits) or 'none'})",
                 derived_from=parents)
        gate = {"value": value, "id": gid, "confirmed_sessions": hits}
    i = len(sessions) - 1
    denom = float(sd.iloc[i]) * math.sqrt(5)
    rev = -float(x.iloc[i - 4:i + 1].sum()) / denom if math.isfinite(denom) and denom > 0 else math.nan
    if math.isfinite(rev):
        rid = ev(fact=f"5-session reversal measure ({ticker})", value=round(float(rev), 4), unit="sd",
                 period=f"{sessions[i - 4]}/{last}", source=PRICE_SOURCE, url=price_url,
                 locator="-(sum of the last 5 company-specific log returns vs SPY) / (prior-20-session sd x sqrt 5); "
                         "positive = recent underperformance", source_tier="T2",
                 available_at=common.bar_available_at(last, stock_at))
        reversal = {"value": round(float(rev), 4), "id": rid, "usable": gate["value"] == "on"}
    else:
        reversal = {"value": None, "usable": False}
        unavailable.append({"metric": "rev5", "reason": "not enough sessions"})

    data = {
        "ticker": ticker, "as_of": last, "benchmark": BENCH, "sessions": table, "gate": gate,
        "reversal_measure": reversal,
        "pending_filings": [{"id": f["id"], "accession": f["accession"], "group": f["group"], "is_news": f["is_news"],
                             "accepted": f["accepted_local"]} for f in pending],
        "tags_approved_by": tags["approved_by"], "unavailable": unavailable,
    }
    return run, ids, data


if __name__ == "__main__":
    sys.exit(common.run_cli(main))
