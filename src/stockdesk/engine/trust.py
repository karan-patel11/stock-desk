"""Trust-layer additions for the own engine (plain code; model output cannot change it).

  parse_stance          FR-10/13: the machine-readable stance line
  check_report          verify.py report mode + fact binding (FR-12: wrong_fact / wrong_period)
  parse_questions       FR-11: chief's round-2 questions as validated JSON
  parse_verdict         FR-17: chief's verdict JSON, proof checks, advice scan
  user_numbers          FR-19: numbers a user types become user_supplied evidence
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from .. import common, verify
from ..common import ToolError

HORIZONS = ("short", "medium", "long")
ANALYST_STANCES = ("bullish", "bearish", "neutral", "no_data")
NEWS_STANCES = ("positive", "negative", "neutral", "insufficient_coverage")
DIRECTIONS = ("bullish", "bearish", "neutral")
TARGETS = ("fundamental", "technical", "news")
_ALIASES = {"sentiment": "news", "fundamentals": "fundamental", "technicals": "technical",
            "theo": "fundamental", "iris": "technical", "remy": "news"}

_STANCE = re.compile(r"^\s*Stance\s*:\s*(?P<body>.+)$", re.IGNORECASE | re.MULTILINE)
_PAIR = re.compile(r"(short|medium|long)\s*=\s*([a-z_]+)", re.IGNORECASE)
_REDIRECT = re.compile(r"^\s*Redirect\s*:\s*(\w+)", re.IGNORECASE | re.MULTILINE)
_EID = re.compile(r"^E\d+$")


def canonical_target(raw: str | None) -> str | None:
    key = (raw or "").strip().lower()
    key = _ALIASES.get(key, key)
    return key if key in TARGETS else None


# --------------------------------------------------------------------------
# Stance line
# --------------------------------------------------------------------------

def parse_stance(role: str, text: str) -> dict[str, str]:
    """Return {short, medium, long}. Raises bad_output if the line is missing, incomplete or has a bad value."""
    allowed = NEWS_STANCES if role == "news" else ANALYST_STANCES
    matches = _STANCE.findall(text or "")
    if not matches:
        raise ToolError("bad_output", "no 'Stance:' line")
    pairs = {h.lower(): v.lower() for h, v in _PAIR.findall(matches[-1])}
    missing = [h for h in HORIZONS if h not in pairs]
    if missing:
        raise ToolError("bad_output", f"stance line is missing {', '.join(missing)}")
    bad = {h: v for h, v in pairs.items() if v not in allowed}
    if bad:
        raise ToolError("bad_output", f"stance values must be one of {'|'.join(allowed)}, got {bad}")
    return {h: pairs[h] for h in HORIZONS}


def confidence_stance(role: str, value: str) -> str:
    """Map a parsed stance to confidence.py's vocabulary (news insufficient_coverage counts as no data)."""
    if role == "news" and value == "insufficient_coverage":
        return "no_data"
    return value


def redirect_of(text: str) -> str | None:
    match = _REDIRECT.search(text or "")
    return canonical_target(match.group(1)) if match else None


# --------------------------------------------------------------------------
# Fact binding (FR-12)
# --------------------------------------------------------------------------

# Most specific first: "gross margin" must win over "margin", "gross profit" over "profit".
FAMILIES: list[tuple[str, tuple[str, ...]]] = [
    ("gross_margin", ("gross margin",)),
    ("operating_margin", ("operating margin",)),
    ("net_margin", ("net margin",)),
    ("gross_profit", ("gross profit",)),
    ("operating_income", ("operating income", "operating profit")),
    ("net_income", ("net income", "net profit")),
    ("eps", ("eps", "earnings per share")),
    ("revenue", ("revenue", "sales")),
    ("debt", ("debt",)),
    ("rsi", ("rsi",)),
    ("atr", ("atr",)),
    ("sma200", ("sma200", "200-day", "200 day")),
    ("sma50", ("sma50", "50-day", "50 day")),
    ("high52", ("52-week high",)),
    ("low52", ("52-week low",)),
    ("volume", ("volume",)),
    ("close", ("last close", "closed at", "close of", "closing price")),
    ("tone", ("tone",)),
]


def family(text: str) -> str | None:
    """Family of the LAST metric phrase in text (closest to the number that follows)."""
    lower = text.lower()
    best: tuple[int, str] | None = None
    for name, phrases in FAMILIES:
        for phrase in phrases:
            for match in re.finditer(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", lower):
                # Prefer the latest position; at the same end position the earlier (more specific) family wins.
                key = match.end()
                if best is None or key > best[0]:
                    best = (key, name)
    return best[1] if best else None


def entry_family(entry: dict[str, Any]) -> str | None:
    fact = str(entry.get("fact", ""))
    head = fact.split(",")[0]          # "Revenue growth YoY, TSTCO ..." -> "Revenue growth YoY"
    return family(head)


_YMD = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")


def _period_bounds(period: str) -> tuple[str, str] | None:
    parts = [p for p in str(period or "").split("/") if common.DATE_RE.match(p)]
    if len(parts) == 2:
        return parts[0], parts[1]
    if len(parts) == 1:
        return parts[0], parts[0]
    return None


def _period_clash(window: str, entry: dict[str, Any]) -> str | None:
    """A stated date or year in the claim's window that cannot belong to the entry's period."""
    bounds = _period_bounds(entry.get("period", ""))
    if not bounds:
        return None
    start, end = bounds
    for match in _YMD.finditer(window):
        stated = match.group(0)
        if not (start <= stated <= end):
            return f"text says {stated}, entry period is {entry['period']}"
    without_dates = _YMD.sub(" ", window)
    for match in _YEAR.finditer(without_dates):
        year = match.group(1)
        if not (start[:4] <= year <= end[:4]):
            return f"text says {year}, entry period is {entry['period']}"
    return None


def fact_binding(run: str, text: str, tol: float | None = None) -> list[dict[str, Any]]:
    """For every cited number whose value matches a cited entry, check that the metric word near it names the
    same fact family and that any stated date or year overlaps the entry's period. Returns failures."""
    failures: list[dict[str, Any]] = []
    cache: dict[str, dict[str, Any] | None] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        cited = [i for group in verify._CITE.findall(line) for i in re.findall(r"E\d+", group)]
        if not cited:
            continue
        entries = []
        for eid in dict.fromkeys(cited):
            if eid not in cache:
                cache[eid] = common.read_evidence(run, eid)
            if cache[eid] is not None:
                entries.append(cache[eid])
        blanked = verify._CITE.sub(lambda m: " " * len(m.group(0)), line)
        scan = verify._mask(blanked)
        previous_end = 0
        for match in verify._NUM_IN_TEXT.finditer(scan):
            if not verify._looks_like_claim(match.group("num"), bool(match.group("suf"))):
                continue
            try:
                quantity = verify.parse_quantity(match.group(0).strip())
            except ToolError:
                continue
            window = blanked[max(previous_end, match.start() - 60):match.start()]
            previous_end = match.end()
            matching = [e for e in entries
                        if verify._matches(quantity, e, tol)[0] or verify._matches(quantity, e, tol, sign=-1.0)[0]]
            if not matching:
                continue  # value failures are verify_report's job
            claim_family = family(window)
            if claim_family is not None:
                same = [e for e in matching if entry_family(e) in (None, claim_family)]
                if not same:
                    e = matching[0]
                    failures.append({"cite": e["id"], "claim": match.group(0).strip(), "status": "FAIL",
                                     "reason": f"wrong_fact: text names {claim_family.replace('_', ' ')}, "
                                               f"{e['id']} is {e['fact']}"})
                    continue
                matching = same
            clashes = [(e, _period_clash(window, e)) for e in matching]
            if all(reason for _, reason in clashes):
                e, reason = clashes[0]
                failures.append({"cite": e["id"], "claim": match.group(0).strip(), "status": "FAIL",
                                 "reason": f"wrong_period: {reason}"})
    return failures


def check_report(run: str, text: str) -> dict[str, Any]:
    """verify.py report mode plus fact binding. Returns {result, results[{cite, claim, status, reason}], ...}.
    Fact-binding failures are appended to verifications.jsonl after verify's PASS lines, so they are the latest
    record for that ID and count as uncorrected until fixed."""
    _, data = verify.verify_report(run, text, None)
    results: list[dict[str, Any]] = []
    for item in data["passed"]:
        results.append({"cite": item["id"], "claim": item["number"], "status": "PASS", "reason": ""})
    for item in data["failed"]:
        for eid in item["blamed"]:
            results.append({"cite": eid, "claim": item["number"], "status": "FAIL", "reason": item["reason"]})
    for item in data["uncited"]:
        results.append({"cite": "", "claim": item["number"], "status": "FAIL", "reason": "uncited number"})
    for eid in data["missing_ids"]:
        results.append({"cite": eid, "claim": "", "status": "FAIL", "reason": "not_found"})
    for match in data["advice"]["matches"]:
        results.append({"cite": "ADVICE", "claim": match["phrase"], "status": "FAIL", "reason": "advice wording"})
    binding = fact_binding(run, text)
    for item in binding:
        common.append_verification(run, item["cite"], item["claim"], "FAIL", "report: " + item["reason"])
        results = [r for r in results if not (r["status"] == "PASS" and r["cite"] == item["cite"]
                                              and r["claim"] == item["claim"])]
        results.append(item)
    ok = data["result"] == "PASS" and not binding
    return {"result": "PASS" if ok else "FAIL", "results": results[:60],
            "failures": [r for r in results if r["status"] == "FAIL"]}


# --------------------------------------------------------------------------
# Structured chief output
# --------------------------------------------------------------------------

def extract_json(text: str) -> Any:
    """The first JSON object in text (models sometimes wrap it in a code fence)."""
    raw = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    if fence:
        raw = fence.group(1)
    start = raw.find("{")
    if start < 0:
        raise ToolError("bad_output", "no JSON object in the reply")
    try:
        obj, _ = json.JSONDecoder().raw_decode(raw[start:])
    except ValueError as exc:
        raise ToolError("bad_output", f"invalid JSON: {exc}") from None
    if not isinstance(obj, dict):
        raise ToolError("bad_output", "JSON reply must be an object")
    return obj


def _ids(run: str, raw: Any, where: str) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(i, str) and _EID.match(i) for i in raw):
        raise ToolError("bad_output", f"{where} must be a list of evidence IDs like E12")
    missing = [i for i in raw if common.read_evidence(run, i) is None]
    if missing:
        raise ToolError("bad_output", f"{where} cites unknown IDs {', '.join(missing)}")
    return list(dict.fromkeys(raw))


def parse_questions(run: str, text: str) -> list[dict[str, Any]]:
    obj = extract_json(text)
    questions = obj.get("questions")
    if not isinstance(questions, list) or not 1 <= len(questions) <= 3:
        raise ToolError("bad_output", "questions must be a list of 1 to 3 items")
    out = []
    for index, item in enumerate(questions):
        if not isinstance(item, dict):
            raise ToolError("bad_output", f"question {index + 1} is not an object")
        target = canonical_target(item.get("target"))
        if target is None:
            raise ToolError("bad_output", f"question {index + 1}: target must be fundamental, technical or news")
        question = str(item.get("question") or "").strip()
        if not question or len(question) > 400:
            raise ToolError("bad_output", f"question {index + 1}: question must be 1 to 400 characters")
        out.append({"target": target, "question": question, "cites": _ids(run, item.get("cites", []),
                                                                          f"question {index + 1} cites")})
    return out


def parse_verdict(run: str, text: str) -> dict[str, Any]:
    """Schema check, proof check (exists, PASS-verified, not user_supplied) and advice scan."""
    obj = extract_json(text)
    horizons = obj.get("horizons")
    if not isinstance(horizons, dict):
        raise ToolError("bad_output", "horizons must be an object with short, medium and long")
    out_h = {}
    for h in HORIZONS:
        item = horizons.get(h)
        if not isinstance(item, dict):
            raise ToolError("bad_output", f"horizons.{h} is missing")
        direction = str(item.get("direction", "")).lower()
        if direction not in DIRECTIONS:
            raise ToolError("bad_output", f"horizons.{h}.direction must be bullish, bearish or neutral")
        why = str(item.get("why") or "").strip()
        if not why or len(why) > 300:
            raise ToolError("bad_output", f"horizons.{h}.why must be 1 to 300 characters")
        out_h[h] = {"direction": direction, "why": why}
    proofs = _ids(run, obj.get("proofs"), "proofs")
    if len(proofs) != 3:
        raise ToolError("bad_output", "exactly 3 distinct proofs are required")
    latest = common.latest_verifications(run)
    for pid in proofs:
        entry = common.read_evidence(run, pid) or {}
        if entry.get("source_tier") == "user_supplied":
            raise ToolError("bad_output", f"{pid} is user-supplied and can never be a proof")
        if latest.get(pid, {}).get("result") != "PASS":
            raise ToolError("bad_output", f"{pid} is not a PASS-verified citation in this run")
    flips = str(obj.get("flips") or "").strip()
    disagreement = str(obj.get("disagreement") or "").strip()
    if not flips or len(flips) > 300:
        raise ToolError("bad_output", "flips must be 1 to 300 characters")
    if len(disagreement) > 300:
        raise ToolError("bad_output", "disagreement must be at most 300 characters")
    prose = "\n".join([*(v["why"] for v in out_h.values()), flips, disagreement])
    advice = verify.advice_matches(prose)
    if advice:
        raise ToolError("bad_output", "advice wording in verdict: " + ", ".join(sorted({m["phrase"] for m in advice})))
    numbers = [m.group(0) for m in verify._NUM_IN_TEXT.finditer(verify._mask(verify._CITE.sub(" ", prose)))
               if verify._looks_like_claim(m.group("num"), bool(m.group("suf")))]
    if numbers:
        raise ToolError("bad_output", "verdict prose must not contain numbers (cite proofs instead): "
                        + ", ".join(numbers[:5]))
    return {"horizons": out_h, "proofs": proofs, "flips": flips, "disagreement": disagreement or "none"}


# --------------------------------------------------------------------------
# User-typed numbers (FR-19)
# --------------------------------------------------------------------------

def user_numbers(run: str, text: str) -> list[str]:
    """Every claim-like number the user typed becomes an evidence entry with tier user_supplied."""
    ids = []
    scan = verify._mask(text or "")
    for match in verify._NUM_IN_TEXT.finditer(scan):
        if not verify._looks_like_claim(match.group("num"), bool(match.group("suf"))):
            continue
        token = match.group(0).strip()
        entry = common.write_evidence(
            run, tool="user", fact=f"User-supplied figure: {token}", value=token, unit="text",
            period=date.today().isoformat(), source="Typed by the user during the run (unverified)",
            url="", locator="interjection text", source_tier="user_supplied")
        ids.append(entry["id"])
    return ids
