"""Trust-layer additions for the own engine (plain code; model output cannot change it).

  parse_stance          FR-10/13: the machine-readable stance line
  parse_claims          typed claims (A4 / C1): fact, event, analysis, schema-checked, fail closed
  check_report          Jev: typed claims bound on value, unit, family and period (primary); text-matching fact
                        binding for prose with no claims (fallback). Typed failure reasons: FAILURE_REASONS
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
# Fact families (shared by typed claims and the prose fallback)
# --------------------------------------------------------------------------

# Most specific first: "gross margin" must win over "margin", "gross profit" over "profit". family() prefers the
# phrase that ends latest, and at the same end position the earlier (more specific) entry here.
FAMILIES: list[tuple[str, tuple[str, ...]]] = [
    ("gross_margin", ("gross margin",)),
    ("operating_margin", ("operating margin",)),
    ("net_margin", ("net margin",)),
    ("gross_profit", ("gross profit",)),
    ("operating_income", ("operating income", "operating profit")),
    ("net_income", ("net income", "net profit")),
    ("eps", ("eps", "earnings per share")),
    ("revenue", ("revenue", "sales")),
    ("debt_current", ("longtermdebtcurrent",)),          # XBRL tag names as fund.py writes them
    ("debt_noncurrent", ("longtermdebtnoncurrent",)),
    ("debt", ("debt",)),
    ("rsi", ("rsi",)),
    ("atr", ("atr",)),
    ("sma200", ("sma200", "200-day", "200 day")),
    ("sma50", ("sma50", "50-day", "50 day")),
    ("high52", ("52-week high",)),
    ("low52", ("52-week low",)),
    ("volume_ratio", ("volume vs",)),
    ("volume", ("volume",)),
    ("close", ("last close", "closed at", "close of", "closing price")),
    ("tone", ("tone",)),
    ("mean_excess_return", ("mean excess return",)),
    ("excess_return", ("excess return",)),
    ("return", ("return",)),
    ("event_count", ("events used",)),
]
FAMILY_NAMES = tuple(name for name, _ in FAMILIES)


def family(text: str) -> str | None:
    """Family of the LAST metric phrase in text (closest to the number that follows)."""
    lower = text.lower()
    best: tuple[int, str] | None = None
    for name, phrases in FAMILIES:
        for phrase in phrases:
            for match in re.finditer(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", lower):
                key = match.end()
                if best is None or key > best[0]:
                    best = (key, name)
    return best[1] if best else None


def entry_family(entry: dict[str, Any]) -> str | None:
    """Family of a ledger entry, or None. Only numeric entries have one: a news headline that happens to say
    "52-week low" is text, not a 52-week low. UNVERIFIED for B2: derived from the fact wording, because entries do not
    store a family yet; an entry the table does not know has none, and a fact claim citing it fails closed."""
    value = entry.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    head = str(entry.get("fact", "")).split(",")[0]   # "Revenue growth YoY, TSTCO ..." -> "Revenue growth YoY"
    return family(head)


_YMD = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")


def _period_bounds(period: str) -> tuple[str, str] | None:
    parts = str(period or "").split("/")
    if not 1 <= len(parts) <= 2 or not all(common.DATE_RE.match(p) for p in parts):
        return None
    return (parts[0], parts[-1]) if parts[0] <= parts[-1] else None


# --------------------------------------------------------------------------
# Typed claims (A4 / C1): the primary check
# --------------------------------------------------------------------------

CLAIM_TYPES = ("fact", "event", "analysis")
# Typed failure reasons (CONTEXT section 6). Every FAIL result's reason starts with one of these, then ": detail".
FAILURE_REASONS = ("off_small", "off_large", "unit_swap", "wrong_fact", "wrong_period", "missing_id", "uncited",
                   "advice")
OFF_SMALL_MAX = 0.10      # a wrong value within 10% of the stored one is off_small, beyond it off_large
MAX_CLAIMS = 40
_SCALE_SWAPS = (1e-6, 1e-3, 1e-2, 1e2, 1e3, 1e6)   # 12.4B <-> 12.4M, 8.1% <-> 8.1, ...


def _cites(raw: Any, where: str) -> list[str]:
    items = [raw] if isinstance(raw, str) else raw
    if items is None:
        return []
    if not isinstance(items, list) or not all(isinstance(i, str) and _EID.match(i) for i in items):
        raise ToolError("bad_output", f"{where}: cite must be an evidence ID like E12, or a list of them")
    return list(dict.fromkeys(items))


def validate_claims(raw: Any) -> list[dict[str, Any]]:
    """Schema check of an analyst's claims list. Raises bad_output (the controller's cue for a repair call).
    fact:     text, value (as displayed, e.g. "12.4B", "8.1%"), unit, family, period, cite (exactly one E id)
    event:    text, cite (one or more E ids)
    analysis: text, cite optional; no figures in the text (a figure must be its own fact claim)"""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_CLAIMS:
        raise ToolError("bad_output", f"claims must be a list of 1 to {MAX_CLAIMS} items")
    out = []
    for index, item in enumerate(raw, 1):
        where = f"claim {index}"
        if not isinstance(item, dict):
            raise ToolError("bad_output", f"{where} is not an object")
        kind = str(item.get("type", "")).lower()
        if kind not in CLAIM_TYPES:
            raise ToolError("bad_output", f"{where}: type must be fact, event or analysis")
        text = item.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise ToolError("bad_output", f"{where}: text must be 1 to 2000 characters")
        cites = _cites(item.get("cite"), where)
        claim: dict[str, Any] = {"type": kind, "text": text.strip(), "cite": cites}
        if kind == "fact":
            value = item.get("value")
            if isinstance(value, bool) or not isinstance(value, (str, int, float)) or str(value).strip() == "":
                raise ToolError("bad_output", f"{where}: a fact needs a value")
            for key in ("unit", "family", "period"):
                if not isinstance(item.get(key), str) or not item[key].strip():
                    raise ToolError("bad_output", f"{where}: a fact needs {key}")
            if item["family"] not in FAMILY_NAMES:
                raise ToolError("bad_output", f"{where}: unknown family {item['family']!r}")
            if len(cites) != 1:
                raise ToolError("bad_output", f"{where}: a fact cites exactly one evidence ID")
            claim.update(value=str(value).strip(), unit=item["unit"].strip(), family=item["family"],
                         period=item["period"].strip(), cite=cites[0])
        elif kind == "event" and not cites:
            raise ToolError("bad_output", f"{where}: an event must cite its source")
        out.append(claim)
    return out


def parse_claims(text: str) -> list[dict[str, Any]]:
    """Claims from a model reply: a JSON object with a "claims" list (code fences allowed)."""
    return validate_claims(extract_json(text).get("claims"))


def _fail(cite: str, claim: str, code: str, detail: str) -> dict[str, Any]:
    assert code in FAILURE_REASONS, code
    return {"cite": cite, "claim": claim, "status": "FAIL", "reason": f"{code}: {detail}", "code": code}


def _pass(cite: str, claim: str, detail: str) -> dict[str, Any]:
    return {"cite": cite, "claim": claim, "status": "PASS", "reason": detail, "code": ""}


def classify_value(quantity: verify.Quantity, entry: dict[str, Any], tol: float | None = None) -> tuple[str, str] | None:
    """None when the figure matches the entry, else (code, detail) with code off_small, off_large or unit_swap."""
    ok, reason = verify._matches(quantity, entry, tol)
    if ok:
        return None
    stored = entry.get("value")
    shown = f"stored {stored} {entry.get('unit')}"
    if reason and reason.startswith("unit_mismatch"):
        return "unit_swap", f"{reason.split(': ', 1)[-1]}; {shown}"
    if reason == "stored_value_not_numeric":
        return "wrong_fact", f"cited entry is not a number ({shown})"
    for factor in _SCALE_SWAPS:
        scaled = verify.Quantity(quantity.value * factor, quantity.half_ulp * factor, quantity.kind, quantity.text)
        if verify._matches(scaled, entry, tol)[0]:
            return "unit_swap", f"off by a factor of {1 / factor:g}; {shown}"
    stored_f = float(stored)
    rel = abs(quantity.value - stored_f) / abs(stored_f) if stored_f else float("inf")
    return ("off_small" if rel <= OFF_SMALL_MAX else "off_large"), f"{rel:.1%} from the {shown}"


def _figures(text: str) -> list[str]:
    """Claim-like figures in text, ignoring citations, dates, years, URLs and the other verify.py masks."""
    scan = verify._mask(verify._CITE.sub(lambda m: " " * len(m.group(0)), text or ""))
    return [m.group(0).strip() for m in verify._NUM_IN_TEXT.finditer(scan)
            if verify._looks_like_claim(m.group("num"), bool(m.group("suf")))]


def check_claim(run: str, claim: dict[str, Any], cache: dict[str, Any] | None = None,
                tol: float | None = None) -> list[dict[str, Any]]:
    """Results for one validated claim. A fact must match its entry on value, unit, family and period."""
    cache = {} if cache is None else cache

    def entry(eid: str) -> dict[str, Any] | None:
        if eid not in cache:
            cache[eid] = common.read_evidence(run, eid)
        return cache[eid]

    results: list[dict[str, Any]] = []
    for match in verify.advice_matches(claim["text"]):
        results.append(_fail("ADVICE", match["phrase"], "advice", "advice wording"))
    if claim["type"] != "fact":
        for eid in claim["cite"]:
            if entry(eid) is None:
                results.append(_fail(eid, "", "missing_id", "no such evidence ID in this run"))
        if claim["type"] == "analysis":
            # Event text is not scanned: 8-K item numbers ("2.02") read as figures. Its exact-quote check is B3.
            for figure in _figures(claim["text"]):
                results.append(_fail("", figure, "uncited", "a figure in an analysis claim must be a fact claim"))
        return results

    eid, value = claim["cite"], claim["value"]
    found = entry(eid)
    if found is None:
        return results + [_fail(eid, value, "missing_id", "no such evidence ID in this run")]
    try:
        quantity = verify.parse_quantity(value)
    except ToolError:
        return results + [_fail(eid, value, "wrong_fact", f"value {value!r} is not a figure")]
    if claim["unit"] != found.get("unit"):
        return results + [_fail(eid, value, "unit_swap",
                                f"claim says unit {claim['unit']!r}, entry unit is {found.get('unit')!r}")]
    off = classify_value(quantity, found, tol)
    if off:
        return results + [_fail(eid, value, *off)]
    stored_family = entry_family(found)
    if stored_family != claim["family"]:
        return results + [_fail(eid, value, "wrong_fact", f"claim says {claim['family']}, {eid} is "
                                f"{stored_family or 'of no known family'} ({found.get('fact')})")]
    declared, stored = _period_bounds(claim["period"]), _period_bounds(found.get("period", ""))
    if declared is None or stored is None:
        return results + [_fail(eid, value, "wrong_period",
                                f"cannot compare periods {claim['period']!r} and {found.get('period')!r}")]
    if declared[1] < stored[0] or stored[1] < declared[0]:
        return results + [_fail(eid, value, "wrong_period",
                                f"claim period {claim['period']} does not overlap {found['period']}")]
    others = [f for f in _figures(claim["text"]) if f != value]
    for figure in others:
        results.append(_fail("", figure, "uncited", "a figure in the text that the claim does not declare"))
    if not results:
        results.append(_pass(eid, value, f"matches stored {found['value']} {found['unit']}"))
    return results


def check_claims(run: str, claims: list[dict[str, Any]], tol: float | None = None) -> list[dict[str, Any]]:
    cache: dict[str, Any] = {}
    results = []
    for claim in claims:
        results.extend(check_claim(run, claim, cache, tol))
    return results


def undeclared_figures(text: str, claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Figures in the prose that no fact claim declares (CONTEXT section 5, step 4: undeclared numbers fail)."""
    declared = []
    for claim in claims:
        if claim["type"] == "fact":
            try:
                declared.append(verify.parse_quantity(claim["value"]))
            except ToolError:
                pass
    out = []
    for figure in _figures(text):
        try:
            q = verify.parse_quantity(figure)
        except ToolError:
            q = None
        if q is None or not any(q.kind == d.kind and abs(q.value - d.value) <= max(q.half_ulp, d.half_ulp) + 1e-12
                                for d in declared):
            out.append(_fail("", figure, "uncited", "a figure in the prose that no fact claim declares"))
    return out


# --------------------------------------------------------------------------
# Prose fallback: text-matching fact binding, for prose with no claims (answers, user-facing text)
# --------------------------------------------------------------------------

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
    """Prose only. For every cited number whose value matches a cited entry, check that the metric word near it
    names the same fact family and that any stated date or year overlaps the entry's period. Returns failures."""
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
                    failures.append(_fail(e["id"], match.group(0).strip(), "wrong_fact",
                                          f"text names {claim_family.replace('_', ' ')}, {e['id']} is {e['fact']}"))
                    continue
                matching = same
            clashes = [(e, _period_clash(window, e)) for e in matching]
            if all(reason for _, reason in clashes):
                e, reason = clashes[0]
                failures.append(_fail(e["id"], match.group(0).strip(), "wrong_period", reason))
    return failures


def _prose_results(run: str, text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """verify.py report mode (which logs its own checks), its failures mapped to the typed reasons, plus fact
    binding. Returns (all results, the fact-binding failures)."""
    _, data = verify.verify_report(run, text, None)
    results: list[dict[str, Any]] = []
    for item in data["passed"]:
        results.append(_pass(item["id"], item["number"], ""))
    for item in data["failed"]:
        quantity = verify.parse_quantity(item["number"])   # verify_report only fails numbers it parsed
        for eid in item["blamed"]:
            code, detail = classify_value(quantity, common.read_evidence(run, eid) or {}) or (
                "wrong_fact", str(item["reason"]))
            results.append(_fail(eid, item["number"], code, detail))
    for item in data["uncited"]:
        results.append(_fail("", item["number"], "uncited", "uncited number"))
    for eid in data["missing_ids"]:
        results.append(_fail(eid, "", "missing_id", "no such evidence ID in this run"))
    for match in data["advice"]["matches"]:
        results.append(_fail("ADVICE", match["phrase"], "advice", "advice wording"))
    binding = fact_binding(run, text)
    for item in binding:
        results = [r for r in results if not (r["status"] == "PASS" and r["cite"] == item["cite"]
                                              and r["claim"] == item["claim"])]
        results.append(item)
    return results, binding


def _log(run: str, results: list[dict[str, Any]]) -> None:
    """Append every result on an evidence ID to verifications.jsonl: PASS lines first, then FAIL lines, so a failure
    is the latest record for its ID and counts as uncorrected until fixed."""
    for status in ("PASS", "FAIL"):
        for r in results:
            if r["status"] == status and _EID.match(r["cite"] or ""):
                common.append_verification(run, r["cite"], r["claim"] or None, status,
                                           "report: " + (r["reason"] or "PASS"))


def _dedupe(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen, out = set(), []
    for r in results:
        key = (r["cite"], str(r["claim"]), r["status"], r["code"])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def check_report(run: str, text: str, claims: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Jev's check of one analyst reply. Returns {result, mode, results[{cite, claim, status, reason, code}],
    failures}. Every FAIL reason starts with one of FAILURE_REASONS.

    mode "claims" (primary): every typed claim is checked on its own (value, unit, family, period), and the prose may
    contain no figure that a fact claim does not declare. mode "prose" (fallback, only when there are no claims, such
    as a user-facing answer): verify.py report mode plus text-matching fact binding. Both log to verifications.jsonl."""
    if claims is None:
        results, binding = _prose_results(run, text)
        _log(run, binding)
        mode = "prose"
    else:
        advice = verify.advice_matches(text)
        results = _dedupe(check_claims(run, claims) + undeclared_figures(text, claims)
                          + [_fail("ADVICE", m["phrase"], "advice", "advice wording") for m in advice])
        _log(run, results)
        claim_advice = [r["claim"] for r in results if r["code"] == "advice"]
        common.append_verification(run, common.ADVICE_ID, sorted(set(claim_advice)) or None,
                                   "FAIL" if claim_advice else "PASS", "report: advice scan (claims and prose)")
        mode = "claims"
    failures = [r for r in results if r["status"] == "FAIL"]
    return {"result": "FAIL" if failures else "PASS", "mode": mode, "results": results[:60], "failures": failures}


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
