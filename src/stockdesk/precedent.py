#!/usr/bin/env python3
"""precedent.py TICKER (--dates 2023-09-15,2024-03-21 [--urls U1,U2] | --from-8k) [--etf XLY] [--windows 5,30,90,250] [--run RUN]

For each past event: the stock's return minus its sector ETF's return over each window, then the
mean across events. Uses total-return (adjusted) closes for both.

Convention (stored in every entry's locator so it is auditable):
- day 0 = the first trading session on or after the event date (weekend events roll forward).
- base = the close of the session BEFORE day 0.
- a window of N = the close N sessions after the base, i.e. N sessions starting with day 0.
- sessions are the dates present in BOTH price series.
An event whose window is not fully inside the price history is skipped for that window, with the reason.
small_sample is true when fewer than 3 events could be used. --urls (same order as --dates) are the
opened source pages for each event date; missing ones are reported in data.warnings.

--from-8k takes the events from SEC instead of the caller: every Form 8-K carrying item 2.02 (Results of Operations,
labelled by config/tags_8k.json through move.py, never a second copy of the rules), its event date the session the
market first saw it (acceptance time UTC -> New York, at or after the 16:00 close -> next session). An item-2.02
8-K reaching the market within MERGE_SESSIONS sessions of the previous one is the same event (DECISIONS A24): the
event keeps the earliest filing, and its evidence lists every merged accession. Default windows 5,30,90,250; at most
MAX_8K_EVENTS distinct events, the most recent; SEC is read further back (EARNINGS_MAX_LOOKBACK_DAYS) when the first
lookback holds fewer. Those event dates are T1 entries, so the returns and excess returns derived from them are T2
(DECISIONS A15).
"""
from __future__ import annotations

import sys
from bisect import bisect_left
from datetime import date, datetime, timedelta
from typing import Any, Sequence

from . import common, fund, move
from .common import ToolError

SOURCE = "Yahoo Finance via yfinance (unofficial, disclosed): daily bars, total-return adjusted (auto_adjust=True)"
MAX_EVENTS = 12
MAX_8K_EVENTS = 40       # ASSUMED: about ten years of quarterly results; D3 shows n < 30 as cases, never as a signal
EARNINGS_ITEM = "2.02"
EARNINGS_LOOKBACK_DAYS = 11 * 366   # 40 quarters plus a year of slack
EARNINGS_MAX_LOOKBACK_DAYS = 16 * 366   # read further back once if 11 years hold fewer than 40 distinct events
MERGE_SESSIONS = 10      # DECISIONS A24: an item-2.02 8-K within 10 sessions of the previous one is the same event
MAX_WINDOW = 250  # about one trading year: the long-horizon precedent window
CONVENTION = ("day 0 = first session on/after the event date; base = close of the prior session; "
              "window N = close N sessions after the base; excess = stock return - ETF return")


def parse_list(raw: str, what: str) -> list[str]:
    items = [part.strip() for part in (raw or "").split(",") if part.strip()]
    if not items:
        raise ToolError("bad_input", f"{what} must not be empty")
    return items


def event_returns(stock, etf, event: str, window: int) -> dict[str, Any] | str:
    """Return the window's numbers, or a string explaining why this event/window cannot be used."""
    sessions = sorted(set(stock.index) & set(etf.index))
    day0 = bisect_left(sessions, event)
    if day0 >= len(sessions):
        return "event is after the last available session"
    if (datetime.strptime(sessions[day0], "%Y-%m-%d") - datetime.strptime(event, "%Y-%m-%d")).days > 7:
        return f"no trading session within 7 days after the event (next is {sessions[day0]})"
    base = day0 - 1
    if base < 0:
        return "no session before the event in the price history"
    end = base + window
    if end >= len(sessions):
        return f"window of {window} sessions is not complete in the price history"
    base_date, end_date = sessions[base], sessions[end]
    s0, s1 = float(stock.loc[base_date]), float(stock.loc[end_date])
    e0, e1 = float(etf.loc[base_date]), float(etf.loc[end_date])
    if s0 <= 0 or e0 <= 0:
        return "non-positive base price"
    stock_ret, etf_ret = s1 / s0 - 1, e1 / e0 - 1
    return {"day0": sessions[day0], "base_date": base_date, "end_date": end_date,
            "stock_return": stock_ret, "etf_return": etf_ret, "excess": stock_ret - etf_ret}


def earnings_filings(ticker: str, today_text: str, lookback_days: int = EARNINGS_LOOKBACK_DAYS) -> list[dict[str, Any]]:
    """Every 8-K carrying item 2.02 accepted in the last lookback_days, oldest first, from SEC submissions (labels
    via move.py), reading SEC's older-filings pages as far back as that needs. Not yet merged or capped: repeat
    filings are merged into events against trading sessions (earnings_events)."""
    tags = move.load_tags()
    since = (datetime.strptime(today_text, "%Y-%m-%d") - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    cik, rows, _url, _at = move._filings(ticker, since=since)
    out = []
    for r in rows:
        if r["form"] != "8-K" or not r["accepted"]:
            continue
        label = move.label_filing(r["items"], tags)
        accepted = common.sec_accepted_utc(r["accepted"])
        if label is None or EARNINGS_ITEM not in label["codes"] or accepted is None:
            continue
        acc = r["accession"].replace("-", "")
        out.append({**r, **label, "accepted_utc": accepted, "cik": r.get("cik") or cik,
                    "url": move.FILING_URL.format(cik=int(r.get("cik") or cik), acc=acc)})
    if not out:
        raise ToolError("no_data", f"no 8-K item {EARNINGS_ITEM} filings for {ticker} since {since}")
    out.sort(key=lambda f: (f["accepted_utc"], f["accession"]))
    return out


def earnings_events(filings: list[dict[str, Any]], sessions: list[str], limit: int = MAX_8K_EVENTS
                    ) -> tuple[list[tuple[str, str]], dict[str, dict[str, Any]], list[str]]:
    """(event session, filing URL) pairs for the newest `limit` distinct events, the filing behind each session, and
    warnings for filings the market had not seen by the last session.

    A filing whose reaction session is within MERGE_SESSIONS sessions of the previous filing's joins that event
    (DECISIONS A24): the event keeps the earliest filing (its session, URL and acceptance time) and lists the later
    ones under "merged" as {accession, accepted, session}."""
    tags = move.load_tags()
    index = {s: i for i, s in enumerate(sessions)}
    groups: list[dict[str, Any]] = []
    previous: int | None = None
    skipped = []
    for f in filings:
        session, local = move.reaction_session(f["accepted"], sessions, tags)
        if session is None:
            skipped.append(f"8-K {f['accession']} reached the market after the last session in the price data")
            continue
        if (datetime.strptime(session, "%Y-%m-%d") - datetime.strptime(local[:10], "%Y-%m-%d")).days > 7:
            # before the price history starts (reaction_session would hand back the first session): not an event
            skipped.append(f"8-K {f['accession']} ({local[:10]}) has no trading session within 7 days in the price data")
            continue
        at = index[session]
        if previous is not None and at - previous <= MERGE_SESSIONS:
            groups[-1]["merged"].append({"accession": f["accession"], "accepted": local, "session": session})
        else:
            groups.append({**f, "accepted_local": local, "session": session, "merged": []})
        previous = at
    groups = groups[-limit:] if limit else groups
    by_session = {g["session"]: g for g in groups}
    pairs = [(g["session"], g["url"]) for g in groups]
    return pairs, by_session, skipped


def main(argv: Sequence[str], today: date | None = None) -> tuple[str | None, list[str], dict[str, Any]]:
    parser = common.ContractParser(prog="precedent.py", description="Excess returns after past events.")
    parser.add_argument("ticker")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--dates", help="comma-separated event dates, YYYY-MM-DD")
    source.add_argument("--from-8k", action="store_true", help="events = SEC 8-K item 2.02 filings (earnings)")
    parser.add_argument("--etf", default=None, help="sector ETF ticker (default: config/sector_etf.json)")
    parser.add_argument("--windows", default=None, help="comma-separated window lengths in sessions "
                                                        "(default 5,30; 5,30,90,250 with --from-8k)")
    parser.add_argument("--urls", default=None, help="comma-separated source URLs, same order as --dates")
    common.add_run_argument(parser)
    args = parser.parse_args(list(argv))
    ticker = common.normalize_ticker(args.ticker)
    run = common.resolve_run(args.run)
    today_text = (today or common.utc_now().date()).isoformat()

    filings: list[dict[str, Any]] = []
    if args.from_8k:
        if args.urls is not None:
            raise ToolError("bad_input", "--urls goes with --dates; --from-8k links each event to its SEC filing")
        filings = earnings_filings(ticker, today_text)
        dates = sorted({f["accepted_utc"][:10] for f in filings})   # bounds only; events are set after merging
    else:
        dates = [common.parse_date(d) for d in parse_list(args.dates, "--dates")]
        if len(set(dates)) != len(dates):
            raise ToolError("bad_input", "--dates contains duplicates")
        if len(dates) > MAX_EVENTS:
            raise ToolError("bad_input", f"at most {MAX_EVENTS} events")
    if any(d > today_text for d in dates):
        raise ToolError("bad_input", "an event date is in the future")
    urls: list[str | None] = [None] * len(dates)
    if args.urls is not None:
        urls = parse_list(args.urls, "--urls")
        if len(urls) != len(dates):
            raise ToolError("bad_input", "--urls must have the same number of entries as --dates")
        if any(not u.startswith(("http://", "https://")) for u in urls):
            raise ToolError("bad_input", "every --urls entry must start with http:// or https://")
    try:
        default_windows = "5,30,90,250" if args.from_8k else "5,30"
        windows = sorted({int(w) for w in parse_list(args.windows or default_windows, "--windows")})
    except ValueError as exc:
        raise ToolError("bad_input", "--windows must be integers") from exc
    if any(not 1 <= w <= MAX_WINDOW for w in windows):
        raise ToolError("bad_input", f"each window must be between 1 and {MAX_WINDOW} sessions")

    if args.etf:
        etf, etf_source = args.etf.strip().upper(), "--etf"
    else:   # DECISIONS A25: override, then the SIC range; unmapped fails closed, never SPY
        found = fund.sector_benchmark(ticker, None) or fund.sector_benchmark(ticker, fund.company_sic(ticker))
        if found is None:
            raise ToolError("no_data", f"no sector benchmark for {ticker}: its SIC code is not mapped in "
                                       "config/sector_etf.json (DECISIONS A25)")
        etf, etf_source = found
    etf = common.normalize_ticker(etf)

    pairs = sorted(zip(dates, urls))
    start = (datetime.strptime(pairs[0][0], "%Y-%m-%d") - timedelta(days=14)).strftime("%Y-%m-%d")
    stock_frame, stock_at = common.fetch_prices(ticker, start=start, auto_adjust=True)
    etf_frame, etf_at = common.fetch_prices(etf, start=start, auto_adjust=True)
    stock_close, etf_close = stock_frame["Close"], etf_frame["Close"]
    retrieved_at = min(stock_at, etf_at)
    history = f"https://finance.yahoo.com/quote/{ticker}/history/"

    ids: list[str] = []
    warnings: list[str] = []
    events_out: list[dict[str, Any]] = []
    excess_by_window: dict[int, list[tuple[str, float]]] = {w: [] for w in windows}
    used_events: set[str] = set()

    def record(fact: str, value: Any, unit: str, period: str, source: str, url: str, locator: str,
               derived_from: list[str] | None = None, tier: str = "T2", available_at: str | None = None) -> str:
        entry = common.write_evidence(run, tool="precedent.py", fact=fact, value=value, unit=unit, period=period,
                                      source=source, url=url, locator=locator, derived_from=derived_from,
                                      source_tier=tier,
                                      retrieved_at=retrieved_at, available_at=available_at)
        ids.append(entry["id"])
        return entry["id"]

    sessions = sorted(set(stock_close.index) & set(etf_close.index))
    if args.from_8k:
        pairs, sec_events, skipped = earnings_events(filings, sessions)
        if len(pairs) < MAX_8K_EVENTS:   # read further back once: fewer than 40 distinct events in the first lookback
            older = earnings_filings(ticker, today_text, EARNINGS_MAX_LOOKBACK_DAYS)
            if older[0]["accepted_utc"] < filings[0]["accepted_utc"]:
                filings = older
                start = (datetime.strptime(filings[0]["accepted_utc"][:10], "%Y-%m-%d")
                         - timedelta(days=14)).strftime("%Y-%m-%d")
                stock_frame, stock_at = common.fetch_prices(ticker, start=start, auto_adjust=True)
                etf_frame, etf_at = common.fetch_prices(etf, start=start, auto_adjust=True)
                stock_close, etf_close = stock_frame["Close"], etf_frame["Close"]
                retrieved_at = min(stock_at, etf_at)
                sessions = sorted(set(stock_close.index) & set(etf_close.index))
                pairs, sec_events, skipped = earnings_events(filings, sessions)
        warnings.extend(skipped)
        if not pairs:
            raise ToolError("no_data", f"no 8-K item {EARNINGS_ITEM} filing for {ticker} falls inside the price history")

    for event, url in pairs:
        if args.from_8k:
            f = sec_events[event]
            merged = "".join(f"; merged as the same event (A24, within {MERGE_SESSIONS} sessions): accession "
                             f"{m['accession']}, accepted {m['accepted']}, session {m['session']}" for m in f["merged"])
            if f.get("via"):   # DECISIONS A26: filed under the predecessor issuer's CIK
                merged += f"; filed under predecessor CIK {f['cik']} (link: reorganization filing {f['via']})"
            event_id = record(f"Earnings 8-K (item {EARNINGS_ITEM}) reaction session for {ticker}", event, "date", event,
                              move.SEC_SOURCE, url,
                              f"accession {f['accession']}, accepted {f['accepted_local']} (SEC stamp {f['accepted']} "
                              f"UTC); 16:00 New York cutoff; items {';'.join(f['codes'])}{merged}",
                              tier="T1", available_at=f["accepted_utc"])
        else:
            if url is None:
                warnings.append(f"no source URL supplied for event {event}; the chief must not present it as sourced")
            event_id = record(f"Precedent event date for {ticker}", event, "date", event,
                              "Supplied by the caller from an opened source" if url else "Supplied by the caller (no source URL)",
                              url or "none supplied", "event date as given to precedent.py",
                              tier="unrated")  # a date the caller read on a web page, not market data
        row: dict[str, Any] = {"date": event, "id": event_id, "url": url, "windows": {}, "skipped": {}}
        if args.from_8k:
            f = sec_events[event]
            row["filings"] = [f["accession"]] + [m["accession"] for m in f["merged"]]
        for window in windows:
            result = event_returns(stock_close, etf_close, event, window)
            if isinstance(result, str):
                row["skipped"][str(window)] = result
                continue
            locator = f"{CONVENTION}; day0 {result['day0']}"
            period = f"{result['base_date']}/{result['end_date']}"
            closed = common.bar_available_at(result["end_date"], retrieved_at)
            s_id = record(f"{ticker} return, {window} sessions after {event}", round(result["stock_return"], 6),
                          "ratio", period, SOURCE, history, locator, available_at=closed)
            e_id = record(f"{etf} return, {window} sessions after {event}", round(result["etf_return"], 6),
                          "ratio", period, SOURCE, f"https://finance.yahoo.com/quote/{etf}/history/", locator,
                          available_at=closed)
            x_id = record(f"Excess return of {ticker} vs {etf}, {window} sessions after {event}",
                          round(result["excess"], 6), "ratio", period, "Derived by precedent.py from ledger entries",
                          history, f"{locator}; excess = stock return - ETF return", derived_from=[s_id, e_id, event_id])
            row["windows"][str(window)] = {
                "stock_return": {"id": s_id, "value": round(result["stock_return"], 6)},
                "etf_return": {"id": e_id, "value": round(result["etf_return"], 6)},
                "excess": {"id": x_id, "value": round(result["excess"], 6)},
            }
            excess_by_window[window].append((x_id, result["excess"]))
            used_events.add(event)
        events_out.append(row)

    summary: dict[str, Any] = {}
    for window, items in excess_by_window.items():
        if not items:
            summary[str(window)] = {"n": 0, "mean_excess": None, "small_sample": True}
            warnings.append(f"no usable events for the {window}-session window")
            continue
        mean = sum(v for _, v in items) / len(items)
        parents = [i for i, _ in items]
        small = len(items) < 3
        mean_id = record(f"Mean excess return of {ticker} vs {etf}, {window} sessions, {len(items)} events"
                         + (" (small sample)" if small else ""), round(mean, 6), "ratio",
                         f"{pairs[0][0]}/{pairs[-1][0]}", "Derived by precedent.py from ledger entries", history,
                         "arithmetic mean of the excess returns", derived_from=parents)
        n_id = record(f"Events used, {window}-session window, {ticker}", len(items), "count",
                      f"{pairs[0][0]}/{pairs[-1][0]}", "Derived by precedent.py from ledger entries", history,
                      "count of events with a complete window", derived_from=parents)
        summary[str(window)] = {"n": len(items), "n_id": n_id, "small_sample": small,
                                "mean_excess": {"id": mean_id, "value": round(mean, 6)}}

    data = {
        "ticker": ticker, "etf": etf, "etf_source": etf_source, "windows": windows, "convention": CONVENTION, "events": events_out,
        "event_source": f"SEC 8-K item {EARNINGS_ITEM}" if args.from_8k else "caller",
        "summary": summary, "n_events_used": len(used_events), "small_sample": len(used_events) < 3,
        "warnings": warnings, "retrieved_at": retrieved_at,
    }
    return run, ids, data


if __name__ == "__main__":
    sys.exit(common.run_cli(main))
