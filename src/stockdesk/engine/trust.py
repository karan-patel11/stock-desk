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
NEVER_SUPPORT = ("user_supplied", "excluded")   # discussable, never support for a fact, an event or a proof
FACT_TIERS = ("T1", "T2", "T3", "T4")   # CONTEXT section 6: only these support a fact claim or a proof
EVENT_ONLY = ("unrated", "company_statement")   # A16 (unrated); A18 ASSUMED (company_statement): events only


def tier_of(entry: dict[str, Any]) -> str:
    """An entry's tier; an entry without one (a ledger older than tiers) counts as unrated."""
    return entry.get("source_tier") or "unrated"


def fact_support(entry: dict[str, Any]) -> str | None:
    """Why the entry cannot back a fact claim or a proof, or None when it can (tiers T1-T4 only)."""
    tier = tier_of(entry)
    if tier in NEVER_SUPPORT:
        return f"source tier {tier} can never support a claim"
    if tier == "unrated":
        return f"unrated source: {entry.get('id')} ({entry.get('tool') or 'unknown tool'}) can back an event claim only"
    if tier not in FACT_TIERS:
        return f"source tier {tier}: {entry.get('id')} can back an event claim only"
    return None
OFF_SMALL_MAX = 0.10      # a wrong value within 10% of the stored one is off_small, beyond it off_large
MAX_CLAIMS = 40
_SCALE_SWAPS = (1e-6, 1e-3, 1e-2, 1e2, 1e3, 1e6)   # 12.4B <-> 12.4M, 8.1% <-> 8.1, ...


def available_at(entry: dict[str, Any]) -> str | None:
    """When the fact reached the market; entries written before B2 fall back to retrieved_at."""
    return entry.get("available_at") or entry.get("retrieved_at")


def late(entry: dict[str, Any], as_of: str) -> str | None:
    """The look-ahead guard (CONTEXT section 6): a reason when the entry was not available at as_of, else None.
    An entry with no time at all fails closed."""
    at = available_at(entry)
    if not at:
        return f"{entry.get('id')} has no available_at; cannot show it was known by {as_of}"
    if at > as_of:
        return f"{entry.get('id')} became available at {at}, after the run's as-of time {as_of}"
    return None


def usable(run: str, ids: list[str], as_of: str | None = None) -> list[str]:
    """The bundler's filter: the IDs that exist and were available at as_of (default: now)."""
    as_of = as_of or common.utc_iso()
    out = []
    for eid in ids:
        entry = common.read_evidence(run, eid)
        if entry is not None and late(entry, as_of) is None:
            out.append(eid)
    return out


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
                tol: float | None = None, as_of: str | None = None) -> list[dict[str, Any]]:
    """Results for one validated claim. Every cited entry must exist and be available at as_of (default: now; a
    later entry fails as missing_id: it did not exist yet). A fact must match its entry on value, unit, family and
    period. A fact or an event may not rest on a user_supplied or excluded entry (wrong_fact)."""
    cache = {} if cache is None else cache
    as_of = as_of or common.utc_iso()

    def entry(eid: str) -> dict[str, Any] | None:
        if eid not in cache:
            cache[eid] = common.read_evidence(run, eid)
        return cache[eid]

    results: list[dict[str, Any]] = []
    for match in verify.advice_matches(claim["text"]):
        results.append(_fail("ADVICE", match["phrase"], "advice", "advice wording"))
    if claim["type"] != "fact":
        for eid in claim["cite"]:
            found = entry(eid)
            if found is None:
                results.append(_fail(eid, "", "missing_id", "no such evidence ID in this run"))
            elif late(found, as_of):
                results.append(_fail(eid, "", "missing_id", late(found, as_of)))
            elif claim["type"] == "event" and tier_of(found) in NEVER_SUPPORT:
                results.append(_fail(eid, "", "wrong_fact", f"source tier {tier_of(found)} can never support a claim"))
        if claim["type"] == "analysis":
            # Event text is not scanned: 8-K item numbers ("2.02") read as figures. Its exact-quote check is B3.
            for figure in _figures(claim["text"]):
                results.append(_fail("", figure, "uncited", "a figure in an analysis claim must be a fact claim"))
        return results

    eid, value = claim["cite"], claim["value"]
    found = entry(eid)
    if found is None:
        return results + [_fail(eid, value, "missing_id", "no such evidence ID in this run")]
    if late(found, as_of):
        return results + [_fail(eid, value, "missing_id", late(found, as_of))]
    if fact_support(found):
        return results + [_fail(eid, value, "wrong_fact", fact_support(found))]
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


def check_claims(run: str, claims: list[dict[str, Any]], tol: float | None = None,
                 as_of: str | None = None) -> list[dict[str, Any]]:
    cache: dict[str, Any] = {}
    as_of = as_of or common.utc_iso()
    results = []
    for claim in claims:
        results.extend(check_claim(run, claim, cache, tol, as_of))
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


def _prose_results(run: str, text: str, as_of: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """verify.py report mode (which logs its own checks), its failures mapped to the typed reasons, plus fact
    binding and the look-ahead guard. Returns (all results, the failures verify.py did not log)."""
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
    cited = dict.fromkeys(i for group in verify._CITE.findall(text or "") for i in re.findall(r"E\d+", group))
    for eid in cited:
        entry = common.read_evidence(run, eid)
        if entry is not None and late(entry, as_of):
            binding.append(_fail(eid, "", "missing_id", late(entry, as_of)))
    for item in [r for r in results if r["status"] == "PASS" and r["claim"]]:
        entry = common.read_evidence(run, item["cite"]) or {}
        if fact_support(entry) and not any(b["cite"] == item["cite"] and b["claim"] == item["claim"] for b in binding):
            binding.append(_fail(item["cite"], item["claim"], "wrong_fact", fact_support(entry)))
    for item in binding:
        results = [r for r in results if not (r["status"] == "PASS" and r["cite"] == item["cite"]
                                              and (r["claim"] == item["claim"] or item["code"] == "missing_id"))]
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


def check_report(run: str, text: str, claims: list[dict[str, Any]] | None = None,
                 as_of: str | None = None) -> dict[str, Any]:
    """Jev's check of one analyst reply. Returns {result, mode, results[{cite, claim, status, reason, code}],
    failures}. Every FAIL reason starts with one of FAILURE_REASONS.

    mode "claims" (primary): every typed claim is checked on its own (value, unit, family, period), and the prose may
    contain no figure that a fact claim does not declare. mode "prose" (fallback, only when there are no claims, such
    as a user-facing answer): verify.py report mode plus text-matching fact binding. Both log to verifications.jsonl."""
    as_of = as_of or common.utc_iso()
    if claims is None:
        results, binding = _prose_results(run, text, as_of)
        _log(run, binding)
        mode = "prose"
    else:
        advice = verify.advice_matches(text)
        results = _dedupe(check_claims(run, claims, as_of=as_of) + undeclared_figures(text, claims)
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


def _ids(run: str, raw: Any, where: str, as_of: str | None = None) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(i, str) and _EID.match(i) for i in raw):
        raise ToolError("bad_output", f"{where} must be a list of evidence IDs like E12")
    as_of = as_of or common.utc_iso()
    for eid in raw:
        entry = common.read_evidence(run, eid)
        if entry is None:
            raise ToolError("bad_output", f"{where} cites unknown ID {eid}")
        if late(entry, as_of):
            raise ToolError("bad_output", f"{where}: {late(entry, as_of)}")
    return list(dict.fromkeys(raw))


def parse_questions(run: str, text: str, *, required: bool = False, as_of: str | None = None) -> list[dict[str, Any]]:
    """Yoko's round-2 questions: 0 to 3, at least one when `required` (the primaries disagree on the headline
    horizon; CONTEXT section 5, step 6). Each has a target analyst, the question and the IDs it is about."""
    obj = extract_json(text)
    questions = obj.get("questions")
    if not isinstance(questions, list) or len(questions) > 3:
        raise ToolError("bad_output", "questions must be a list of 0 to 3 items")
    if required and not questions:
        raise ToolError("bad_output", "the primaries disagree on the headline horizon: at least one question is required")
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
        if verify.advice_matches(question):
            raise ToolError("bad_output", f"question {index + 1}: advice wording")
        out.append({"target": target, "question": question,
                    "cites": _ids(run, item.get("cites", []), f"question {index + 1} cites", as_of)})
    return out


def primaries_disagree(horizon: str, stances: dict[str, dict[str, str]]) -> bool:
    """True when the horizon's primary analysts (CONTEXT section 7) with data take different stances."""
    from .confidence import PRIMARY
    seen = {stances[role][horizon] for role in PRIMARY[horizon]
            if role in stances and stances[role][horizon] != "no_data"}
    return len(seen) > 1


def unsupported_shift(round1: dict[str, str], round2: dict[str, str] | None, round1_cites: list[str],
                      round2_cites: list[str]) -> bool:
    """A round-2 stance that changed on any horizon without citing evidence the round-1 report did not already
    cite (CONTEXT section 5, step 6). Confidence then uses the round-1 stance."""
    if not round2:
        return False
    changed = any(round2.get(h) != round1.get(h) for h in HORIZONS)
    return changed and not (set(round2_cites) - set(round1_cites))


FLIP_KINDS = ("metric_threshold", "indicator_state", "event", "narrative")
_REF_NEEDED = ("metric_threshold", "indicator_state", "event")


def _prose_figures(text: str) -> list[str]:
    return [m.group(0) for m in verify._NUM_IN_TEXT.finditer(verify._mask(verify._CITE.sub(" ", text)))
            if verify._looks_like_claim(m.group("num"), bool(m.group("suf")))]


def parse_verdict(run: str, text: str, as_of: str | None = None) -> dict[str, Any]:
    """Yoko's verdict JSON (CONTEXT section 5, step 7): direction and a one-line why per horizon, 3 proof IDs,
    1 to 3 structured flip conditions, disagreement. Proofs must exist, be available at as_of, be PASS-verified and
    never rest on a user_supplied or excluded entry. A flip that names a metric, an indicator or an event must cite
    the entry it is about. The prose carries no figures (they live behind the proof IDs) and no advice wording.
    Confidence is not read from the model: verdict_payload() takes it from engine/confidence.py."""
    as_of = as_of or common.utc_iso()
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
    proofs = _ids(run, obj.get("proofs"), "proofs", as_of)
    if len(proofs) != 3 or len(obj.get("proofs")) != 3:
        raise ToolError("bad_output", "exactly 3 distinct proofs are required")
    latest = common.latest_verifications(run)
    for pid in proofs:
        entry = common.read_evidence(run, pid) or {}
        if fact_support(entry):
            raise ToolError("bad_output", f"{pid} cannot be a proof: {fact_support(entry)}")
        if latest.get(pid, {}).get("result") != "PASS":
            raise ToolError("bad_output", f"{pid} is not a PASS-verified citation in this run")
    raw_flips = obj.get("flips")
    if not isinstance(raw_flips, list) or not 1 <= len(raw_flips) <= 3:
        raise ToolError("bad_output", "flips must be a list of 1 to 3 conditions")
    flips = []
    for index, item in enumerate(raw_flips, 1):
        if not isinstance(item, dict):
            raise ToolError("bad_output", f"flip {index} is not an object")
        kind = str(item.get("kind", ""))
        if kind not in FLIP_KINDS:
            raise ToolError("bad_output", f"flip {index}: kind must be one of {', '.join(FLIP_KINDS)}")
        flip_text = str(item.get("text") or "").strip()
        if not flip_text or len(flip_text) > 300:
            raise ToolError("bad_output", f"flip {index}: text must be 1 to 300 characters")
        ref = item.get("ref")
        if kind in _REF_NEEDED or ref is not None:
            ref = _ids(run, [ref] if isinstance(ref, str) else ref, f"flip {index} ref", as_of)
            if len(ref) != 1:
                raise ToolError("bad_output", f"flip {index}: ref must be one evidence ID")
            ref = ref[0]
        flips.append({"kind": kind, "text": flip_text, "ref": ref})
    disagreement = str(obj.get("disagreement") or "").strip()
    if len(disagreement) > 300:
        raise ToolError("bad_output", "disagreement must be at most 300 characters")
    prose = "\n".join([*(v["why"] for v in out_h.values()), *(f["text"] for f in flips), disagreement])
    advice = verify.advice_matches(prose)
    if advice:
        raise ToolError("bad_output", "advice wording in verdict: " + ", ".join(sorted({m["phrase"] for m in advice})))
    numbers = _prose_figures(prose)
    if numbers:
        raise ToolError("bad_output", "verdict prose must not contain numbers (cite proofs instead): "
                        + ", ".join(numbers[:5]))
    return {"horizons": out_h, "proofs": proofs, "flips": flips, "disagreement": disagreement or "none"}


def headline_horizon(goal: str) -> str:
    """The goal picks the headline horizon; all reads medium (DECISIONS, Horizons and output)."""
    return "medium" if goal == "all" else goal


def citation_counts(run: str) -> dict[str, int]:
    """EVENTS.md verdict citations: verified (latest PASS), total (checked, not withdrawn), corrected."""
    summary = common.citation_summary(run)
    return {"verified": summary["passed"], "total": summary["checked"], "corrected": len(summary["corrected"])}


def verdict_payload(run: str, verdict: dict[str, Any], confidence: dict[str, dict[str, Any]], goal: str) -> dict[str, Any]:
    """The `verdict` event payload (EVENTS.md) from a parsed verdict and engine/confidence.py results per horizon.
    Code writes the headline; the event log validates the result again on append."""
    from . import events
    not_enough = any(confidence[h]["not_enough_evidence"] for h in HORIZONS)
    horizons = {h: {"direction": verdict["horizons"][h]["direction"],
                    "confidence": None if not_enough else confidence[h]["confidence"],
                    "why": verdict["horizons"][h]["why"]} for h in HORIZONS}
    lead = headline_horizon(goal)
    headline = (f"{lead.capitalize()} term: not enough evidence" if not_enough else
                f"{lead.capitalize()} term: {horizons[lead]['direction']} ({horizons[lead]['confidence']} confidence)")
    prose = "\n".join([headline, verdict["disagreement"], *(v["why"] for v in horizons.values()),
                       *(f["text"] for f in verdict["flips"])])
    advice = sorted({m["phrase"] for m in verify.advice_matches(prose)})
    payload = {"headline": headline, "horizons": horizons, "proofs": verdict["proofs"], "flips": verdict["flips"],
               "disagreement": verdict["disagreement"], "citations": citation_counts(run),
               "advice_scan": {"checked": True, "matches": advice}, "disclaimer": events.DISCLAIMER,
               "not_enough_evidence": not_enough}
    events.validate("verdict", "chief", payload)
    return payload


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
