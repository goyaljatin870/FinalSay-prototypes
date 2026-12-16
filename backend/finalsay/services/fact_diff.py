"""Shared structured factual extraction and comparison for FinalSay notices.

Used by both ``SemanticComparisonModel``, ``MockComparisonModel``, and
``services/comparison.py`` so high semantic cosine/NLI similarity on boilerplate
clauses can never mask altered dates, fees, times, rooms, course codes,
reference numbers, departments, negations, or status flips.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re

UNICODE_TOKEN_RE = re.compile(r"[a-z0-9\u0900-\u097f\u0a00-\u0a7f\u0c80-\u0cff]+")

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH_PAT = "|".join(re.escape(m) for m in sorted(_MONTHS, key=len, reverse=True))

_DATE_TOKEN_RE = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_PAT})\.?(?:,?\s+(20\d{{2}}))?\b"
    rf"|\b({_MONTH_PAT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(20\d{{2}}))?\b",
    re.IGNORECASE,
)
_NUMERIC_DMY_RE = re.compile(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})(?!\d)")
_NUMERIC_YMD_RE = re.compile(r"(?<!\d)(20\d{2})-(\d{1,2})-(\d{1,2})(?!\d)")

_SCRAPER_HEADER_LINE_RE = re.compile(
    r"^\s*(?:issued\s+by|subject|title|department|circular\s+code|"
    r"publication\s+date|published(?:\s+date|\s+on)?|official\s+listing)\s*:",
    re.IGNORECASE,
)
_POSTED_HEADER_LINE_RE = re.compile(
    r"^\s*(?:issued\s+by\s*:|subject\s*:|title\s*:|department\s*:|circular\s+code\s*:|"
    r"publication\s+date\s*:|published(?:\s+date|\s+on)?\s*:|official\s+listing\s*:|"
    r"ref(?:erence)?\s*(?:no\.?|number)?\s*[:.]|dated?\s*:)",
    re.IGNORECASE,
)

_AMOUNT_PERCENT_RE = re.compile(
    r"(?:(?:₹|\bINR\b|\bRs\.?|\$)\s*\d[\d,]*(?:\.\d{1,2})?|\b\d+(?:\.\d+)?%)",
    re.IGNORECASE,
)
_TIME_RE = re.compile(
    r"\b(?:(noon|midnight)|(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)|(\d{1,2}):(\d{2})(?:\s*(hrs?|hours?))?)\b",
    re.IGNORECASE,
)
_VENUE_RE = re.compile(
    r"\b(room(?:\s+no\.?)?|hall|gate|bay|stand|stop|platform|terminal|dock|counter|window|entrance|exit|"
    r"auditorium|block|lt|lecture\s+theatre|lab(?:oratory)?|wing|floor|building|sector|zone)\s*[:#\-]?\s*"
    r"([a-z0-9]{1,6}(?:-[a-z0-9]{1,4})?)\b",
    re.IGNORECASE,
)
_COURSE_CODE_RE = re.compile(
    r"\b([A-Z]{2,5}[-\s]?\d{3,4}[A-Z]?)\b"
)
_ACADEMIC_YEAR_RE = re.compile(r"\b(20\d{2})\s*[-–/]\s*(20\d{2}|\d{2})\b")
_SEMESTER_RE = re.compile(
    r"\b(?:sem(?:ester)?\s*[-\s:]?\s*([ivx]{1,4}|\d{1,2})|(odd|even)\s+semester)\b",
    re.IGNORECASE,
)
_REF_LINE_RE = re.compile(
    r"\b(?:ref(?:erence)?|order|notice|circular|memo|f|letter)\s*(?:no\.?|number)?\s*[:.\-#]?\s*([A-Z0-9][A-Z0-9/.\-_]{2,40}\d[A-Z0-9/.\-_]*)",
    re.IGNORECASE,
)
_DEPT_RE = re.compile(
    r"\b((?:department|dept\.?|school|centre|center|faculty)\s+of\s+[a-z][a-z\s&,\-]{2,48}?)(?=[.;,\n]|$|\s+(?:for|on|at|in|will|has|is|are|dated)\b)",
    re.IGNORECASE,
)

_NEGATION_RE = re.compile(
    r"\b(?:not|no\s+longer|never|neither|nor|cannot|can't|will\s+not|won't|"
    r"is\s+not|isn't|are\s+not|aren't|shall\s+not|must\s+not|should\s+not|"
    r"do\s+not|don't|does\s+not|doesn't|did\s+not|didn't|waived|no\s+fee)\b",
    re.IGNORECASE,
)
_MODALITY_POS_RE = re.compile(
    r"\b(?:mandatory|compulsory|must|required|allowed|permitted|eligible|refund(?:ed|able)?)\b",
    re.IGNORECASE,
)
_MODALITY_NEG_RE = re.compile(
    r"\b(?:optional|exempt(?:ed)?|prohibited|forbidden|barred|banned|disallowed|proscribed|"
    r"ineligible|no\s+refund|not\s+permitted|not\s+allowed)\b",
    re.IGNORECASE,
)
_FEE_FREE_RE = re.compile(
    r"\b(?:free\s+of\s+(?:charge|cost)|free\s+for\s+(?:all|every)|is\s+free|gratis|no\s+fee|fee\s+(?:is\s+)?waived|without\s+(?:any\s+)?fee)\b",
    re.IGNORECASE,
)
_FEE_PAID_RE = re.compile(
    r"\b(?:is\s+paid|paid\s+(?:service|journey|shuttle|travel|entry|ticket)|payable|chargeable|fee\s+(?:is\s+)?(?:applicable|required|payable)|must\s+pay|charges\s+apply)\b",
    re.IGNORECASE,
)
_STATUS_PAIRS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "registration_status",
        re.compile(r"\b(?:registration|portal|window|application|allotment)\s+(?:is\s+|are\s+)?(?:now\s+)?open\b", re.I),
        re.compile(r"\b(?:registration|portal|window|application|allotment)\s+(?:is\s+|are\s+)?(?:now\s+)?closed\b", re.I),
    ),
    (
        "schedule_action",
        re.compile(r"\b(?:postponed|rescheduled|deferred)\b", re.I),
        re.compile(r"\b(?:cancelled|canceled|withdrawn)\b", re.I),
    ),
    (
        "delivery_mode",
        re.compile(r"\b(?:online|virtual|remote)\s+(?:mode|exam|examination|classes?|test)\b", re.I),
        re.compile(r"\b(?:offline|in-person|physical)\s+(?:mode|exam|examination|classes?|test)\b", re.I),
    ),
    (
        "fee_requirement",
        re.compile(r"\b(?:free\s+of\s+cost|no\s+fee|fee\s+(?:is\s+)?waived|without\s+(?:any\s+)?fee)\b", re.I),
        re.compile(r"\b(?:fee\s+(?:is\s+)?payable|chargeable|fee\s+applicable|must\s+pay|pay\s+(?:a\s+)?fee)\b", re.I),
    ),
    (
        "eligibility_scope",
        re.compile(r"\b(?:all\s+students|every\s+student|open\s+to\s+all)\b", re.I),
        re.compile(r"\b(?:only\s+(?:final\s+year|regular|hostel|selected)|barred\s+from|not\s+eligible|disqualified)\b", re.I),
    ),
    (
        "schedule_holding",
        re.compile(r"\b(?:held\s+as\s+scheduled|conducted\s+as\s+scheduled|will\s+be\s+held|shall\s+be\s+held)\b", re.I),
        re.compile(r"\b(?:cancelled|canceled|suspended|postponed|deferred|withdrawn)\b", re.I),
    ),
)

_ADDED_POLICY_CUE_RE = re.compile(
    r"\b(?:fee|pay|payable|upi|suspend(?:ed)?|cancel(?:led|ed)?|postpon(?:ed)?|eligib(?:le|ility)|"
    r"mandat(?:ory)?|compuls(?:ory)?|optional|exempt(?:ed)?|prohibited|forbidden|banned|deadline|clos(?:es?|ing)|"
    r"registration|tomorrow|today|tonight|fine|penalt(?:y|ies)|hostel|portal|submit|barred|"
    r"reserv(?:e|ed|ation)|advance|book(?:ed|ing)?|seats?|tickets?|pass(?:es)?|allowed|permitted)\b",
    re.I,
)
_CONTACT_URL_EMAIL_RE = re.compile(
    r"(?:https?://[^\s<>\"']+|(?<!\[)[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
    re.IGNORECASE,
)
_TEMPORAL_BEFORE_RE = re.compile(
    r"\b(?:before|by|until|till|up\s+to|prior\s+to|no\s+later\s+than|latest\s+by|on\s+or\s+before)\b",
    re.IGNORECASE,
)
_TEMPORAL_AFTER_RE = re.compile(
    r"\b(?:after|from|onwards|beyond|starting\s+(?:at|from)|beginning\s+(?:at|from)|at\s+or\s+after)\b",
    re.IGNORECASE,
)
_SCOPE_UNIVERSAL_RE = re.compile(
    r"\b(?:all\s+students|every\s+student|all\s+candidates|everyone|all\s+applicants)\b",
    re.IGNORECASE,
)
_SCOPE_COHORT_NOUN_RE = re.compile(
    r"\b([a-z0-9-]+)\s+(?:students?|candidates?|applicants?)\b",
    re.IGNORECASE,
)
_SCOPE_RESTRICTED_RE = re.compile(
    r"\b(?:only\s+[a-z0-9-]+|(?:first|second|third|fourth|final)[-\s]?year(?:\s+students)?\s+only|"
    r"postgraduate|undergraduate|international|foreign|doctoral|phd|b\.?tech|m\.?tech|mba|"
    r"hostel(?:ler)?s?|day\s+scholars?|exclusively\s+for|except\s+for|excluding)\b",
    re.IGNORECASE,
)
_ROLE_NOUN_RE = re.compile(
    r"\b(students?|candidates?|applicants?|examinees?|invigilators?|supervisors?|proctors?|"
    r"passengers?|drivers?|commuters?|riders?|visitors?|guests?|residents?|hostellers?|"
    r"examiners?|faculty|staff|teachers?|instructors?|wardens?|guards?|parents?|guardians?|coordinators?|hod|dean|registrar)\b",
    re.IGNORECASE,
)
_EVENT_START_RE = re.compile(r"\b(?:starts?|begins?|commences?|opens?)\b", re.IGNORECASE)
_EVENT_END_RE = re.compile(
    r"\b(?:ends?(?!\s+(?:sem(?:ester)?|term|year|of\b))|concludes?|terminates?|closes?|finishes?|expir(?:es?|ing))\b",
    re.IGNORECASE,
)
_GRAMMAR_FILLERS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "that", "this", "these", "those", "it", "its", "of", "to", "in", "for",
    "on", "with", "as", "at", "hereby", "kindly", "please",
}
_MATERIAL_QUALIFIER_RE = re.compile(
    r"\b(?:digital|electronic|soft\s*copy|printed|hard\s*copy|physical|handwritten|"
    r"signed|unsigned|stamped|original|photocopy|xerox|instead|alternative|substitute|"
    r"id|card|slip|letter|certificate|receipt|pass|form|document|proof|medical|"
    r"permission|passport|ticket|seat|reserved|reservation|advance|"
    r"campus|north|south|east|west|central|main|building|annexe|wing|hostel|gate|"
    r"only|exclusively|except|excluding|commuters?|first|second|third|fourth|final|"
    r"postgraduate|undergraduate|international|invigilators?|supervisors?|proctors?|passengers?|drivers?)\b",
    re.IGNORECASE,
)
_OBLIGATION_CLAUSE_RE = re.compile(
    r"\b(?:must|shall|should|required|mandatory|compulsory|bring|carry|submit|present|produce|show|wear|reserve|book|hold|held|arrive)\b",
    re.IGNORECASE,
)


def _canonicalize_time_match(m: re.Match[str]) -> str | None:
    if m.group(1):
        word = m.group(1).casefold()
        return "TIME_12_00" if word == "noon" else "TIME_00_00"
    if m.group(2):
        hr = int(m.group(2))
        mn = int(m.group(3) or 0)
        ampm = m.group(4).replace(".", "").lower()
        if 1 <= hr <= 12 and 0 <= mn < 60:
            if ampm == "pm" and hr != 12:
                hr += 12
            elif ampm == "am" and hr == 12:
                hr = 0
            return f"TIME_{hr:02d}_{mn:02d}"
        return None
    if m.group(5):
        hr = int(m.group(5))
        mn = int(m.group(6))
        if not (0 <= hr <= 23 and 0 <= mn < 60):
            return None
        has_hrs = bool(m.group(7))
        if has_hrs or hr == 0 or hr >= 13:
            return f"TIME_{hr:02d}_{mn:02d}"
        return f"TIME_AMBIG_{hr:02d}_{mn:02d}"
    return None


def _strip_canonical_times(text: str) -> str:
    return _TIME_RE.sub(lambda m: _canonicalize_time_match(m) or m.group(0), text)


def _canonicalize_clause(sentence: str) -> str:
    text = _strip_canonical_times(sentence).casefold()
    text = re.sub(r"\b(?:no\s+later\s+than|latest\s+by|on\s+or\s+before|prior\s+to)\b", " beforebound ", text)
    text = re.sub(r"\b(?:before|until|till|up\s+to)\b", " beforebound ", text)
    text = re.sub(r"\bby(?=\s+(?:time_|\d))", " beforebound ", text)
    text = re.sub(r"\b(?:starting\s+(?:at|from)|beginning\s+(?:at|from)|at\s+or\s+after|onwards|beyond)\b", " afterbound ", text)
    text = re.sub(r"\b(?:hard\s+copy(?:\s+of)?|printed\s+copy(?:\s+of)?|printed)\b", " physicalcopy ", text)
    text = re.sub(r"\b(?:need\s+to|have\s+to|ought\s+to|are\s+required\s+to|is\s+required\s+to)\b", " must ", text)
    text = re.sub(r"\bfree\s+of\s+(?:charge|cost)\b", " free ", text)
    text = re.sub(r"\b(?:permitted|allowed)\b", " allowed ", text)
    return text


def _clause_meaningful_tokens(sentence: str) -> list[str]:
    tokens = UNICODE_TOKEN_RE.findall(_canonicalize_clause(sentence))
    return [tok for tok in tokens if len(tok) >= 2 and tok not in _GRAMMAR_FILLERS]


def _unmatched_meaningful_tokens(source_tokens: list[str], target_tokens: list[str]) -> list[str]:
    target_set = set(target_tokens)
    unmatched: list[str] = []
    for tok in source_tokens:
        if tok in target_set:
            continue
        if len(tok) >= 5 and any(
            len(cand) >= 5 and SequenceMatcher(None, tok, cand).ratio() >= 0.84
            for cand in target_set
        ):
            continue
        unmatched.append(tok)
    return unmatched

_VENUE_NON_CODES = {"is", "are", "was", "will", "the", "for", "and", "of", "in", "on", "at", "no", "to"}


@dataclass(frozen=True)
class FactualDifference:
    category: str
    label: str
    official_value: str
    submitted_value: str
    summary: str

    def as_dict(self) -> dict[str, str]:
        return {
            "category": self.category,
            "label": self.label,
            "official_value": self.official_value,
            "submitted_value": self.submitted_value,
            "summary": self.summary,
        }


def unicode_tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    return {t for t in UNICODE_TOKEN_RE.findall(text.lower()) if len(t) > 2}


def strip_scraper_wrappers(text: str) -> str:
    kept = [line for line in text.splitlines() if not _SCRAPER_HEADER_LINE_RE.match(line)]
    cleaned = "\n".join(kept).strip()
    return cleaned if cleaned else text


def strip_posted_headers(text: str) -> str:
    kept = [line for line in text.splitlines() if not _POSTED_HEADER_LINE_RE.match(line)]
    cleaned = "\n".join(kept).strip()
    return cleaned if len(unicode_tokens(cleaned)) >= 3 else strip_scraper_wrappers(text)


def extract_full_dates(text: str) -> list[tuple[int, int, int | None]]:
    """Return ``(month, day, year)`` tuples parsed from ``text``."""
    dates: list[tuple[int, int, int | None]] = []
    for m in _DATE_TOKEN_RE.finditer(text):
        if m.group(1) and m.group(2):
            day, month_name = int(m.group(1)), m.group(2).lower()
            year = int(m.group(3)) if m.group(3) else None
        elif m.group(4) and m.group(5):
            month_name, day = m.group(4).lower(), int(m.group(5))
            year = int(m.group(6)) if m.group(6) else None
        else:
            continue
        month = _MONTHS.get(month_name)
        if month is not None and 1 <= day <= 31:
            dates.append((month, day, year))
    for m in _NUMERIC_YMD_RE.finditer(text):
        year, month, day = (int(p) for p in m.groups())
        if 1 <= month <= 12 and 1 <= day <= 31:
            dates.append((month, day, year))
    for m in _NUMERIC_DMY_RE.finditer(text):
        day, month, raw_year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        year = 2000 + raw_year if raw_year < 100 else raw_year
        if 1 <= month <= 12 and 1 <= day <= 31:
            dates.append((month, day, year))
    return dates


def dates_conflict(
    premise_dates: list[tuple[int, int, int | None]] | set[tuple[int, int, int | None]],
    hypothesis_dates: list[tuple[int, int, int | None]] | set[tuple[int, int, int | None]],
) -> bool:
    if not premise_dates or not hypothesis_dates:
        return False
    p_md = {(m, d) for m, d, _y in premise_dates}
    h_md = {(m, d) for m, d, _y in hypothesis_dates}
    if p_md != h_md:
        return True
    p_years = {(m, d): y for m, d, y in premise_dates if y is not None}
    h_years = {(m, d): y for m, d, y in hypothesis_dates if y is not None}
    return any(
        md in h_years and p_years[md] != h_years[md]
        for md in p_years
    )


def _format_dates(dates: list[tuple[int, int, int | None]]) -> str:
    seen: list[str] = []
    for m, d, y in dates:
        s = f"{d:02d}/{m:02d}/{y}" if y else f"{d:02d}/{m:02d}"
        if s not in seen:
            seen.append(s)
    return ", ".join(seen)


def _normalize_amount_token(raw: str) -> str:
    cleaned = re.sub(r"\s+", "", raw.casefold())
    cleaned = cleaned.replace("rs.", "rs").replace("₹", "rs").replace("inr", "rs")
    return cleaned.replace(",", "")


def extract_times(text: str) -> set[str]:
    times: set[str] = set()
    for m in _TIME_RE.finditer(text):
        tok = _canonicalize_time_match(m)
        if tok is None:
            continue
        if tok.startswith("TIME_AMBIG_"):
            times.add("ambig:" + tok.removeprefix("TIME_AMBIG_").replace("_", ":"))
        else:
            times.add(tok.removeprefix("TIME_").replace("_", ":"))
    return times


def extract_venue_sequence(text: str) -> list[str]:
    venues: list[str] = []
    for m in _VENUE_RE.finditer(text):
        kind = re.sub(r"\s+", " ", m.group(1).lower()).replace("room no.", "room").replace("room no", "room").strip()
        code = m.group(2).upper()
        if code.lower() in _VENUE_NON_CODES:
            continue
        venues.append(f"{kind} {code}")
    return venues


def extract_venues(text: str) -> set[str]:
    return set(extract_venue_sequence(text))


def extract_course_codes(text: str) -> set[str]:
    codes: set[str] = set()
    for m in _COURSE_CODE_RE.finditer(text):
        raw = re.sub(r"[\s\-]+", "", m.group(1).upper())
        prefix = re.match(r"^[A-Z]+", raw)
        if not prefix:
            continue
        p = prefix.group(0)
        if p.lower() in _MONTHS or p in {"REF", "ORD", "MEM", "NOT", "SEM", "INR", "RS", "EXT", "YEAR", "DATE", "ROOM", "HALL"}:
            continue
        codes.add(raw)
    return codes


def extract_academic_terms(text: str) -> set[str]:
    terms: set[str] = set()
    for m in _ACADEMIC_YEAR_RE.finditer(text):
        y1, y2 = m.group(1), m.group(2)
        if len(y2) == 2:
            y2 = f"{y1[:2]}{y2}"
        terms.add(f"{y1}-{y2}")
    for m in _SEMESTER_RE.finditer(text):
        if m.group(1):
            terms.add(f"sem-{m.group(1).lower()}")
        elif m.group(2):
            terms.add(f"sem-{m.group(2).lower()}")
    return terms


def extract_reference_numbers(text: str) -> set[str]:
    refs: set[str] = set()
    for m in _REF_LINE_RE.finditer(text):
        norm = re.sub(r"[^A-Z0-9]", "", m.group(1).upper())
        if len(norm) >= 4:
            refs.add(norm)
    return refs


def extract_departments(text: str) -> set[str]:
    depts: set[str] = set()
    for m in _DEPT_RE.finditer(text):
        val = re.sub(r"\s+", " ", m.group(1).strip(" .,:;-")).lower()
        if len(val) >= 8:
            depts.add(val)
    return depts


def _sentence_split(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    return [re.sub(r"\s+", " ", part).strip() for part in parts if len(unicode_tokens(part)) >= 2]


def extract_header_fields(text: str) -> dict[str, str]:
    """Extract explicit header lines (Subject/Title, Issuer/Dept, Date, Ref No) without discarding content."""
    fields: dict[str, str] = {}
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        m = re.match(r"^(subject|title)\s*:\s*(.+)$", stripped, re.IGNORECASE)
        if m and "subject" not in fields:
            fields["subject"] = re.sub(r"\s+", " ", m.group(2)).strip()
            continue
        m = re.match(r"^(?:issued\s+by|department|from)\s*:\s*(.+)$", stripped, re.IGNORECASE)
        if m and "issuer" not in fields:
            fields["issuer"] = re.sub(r"\s+", " ", m.group(1)).strip()
            continue
        m = re.match(r"^(?:publication\s+date|published(?:\s+date|\s+on)?|dated?)\s*:\s*(.+)$", stripped, re.IGNORECASE)
        if m and "date" not in fields:
            fields["date"] = re.sub(r"\s+", " ", m.group(1)).strip()
            continue
        m = re.match(r"^(?:ref(?:erence)?\s*(?:no\.?|number)?|circular\s*(?:no\.?|code)?)\s*[:.]\s*(.+)$", stripped, re.IGNORECASE)
        if m and "reference_no" not in fields:
            fields["reference_no"] = re.sub(r"\s+", " ", m.group(1)).strip()
            continue
    return fields


def compare_header_fields(
    official_text: str,
    submitted_text: str,
    *,
    official_title: str | None = None,
    official_issuer: str | None = None,
) -> list[FactualDifference]:
    """Compare explicit header lines; missing in submission is allowed, changed or added is a difference."""
    off = extract_header_fields(official_text)
    sub = extract_header_fields(submitted_text)
    if official_title and "subject" not in off:
        off["subject"] = re.sub(r"\s+", " ", official_title).strip()
    if official_issuer and "issuer" not in off:
        off["issuer"] = re.sub(r"\s+", " ", official_issuer).strip()

    diffs: list[FactualDifference] = []
    if "date" in sub:
        sub_d = extract_full_dates(sub["date"])
        off_d = extract_full_dates(off["date"]) if "date" in off else []
        if off_d:
            if not sub_d or dates_conflict(off_d, sub_d):
                diffs.append(
                    FactualDifference(
                        category="header_date",
                        label="Header Issue Date",
                        official_value=off["date"],
                        submitted_value=sub["date"],
                        summary=f"Header date conflict: official lists '{off['date']}', submitted states '{sub['date']}'.",
                    )
                )
        elif "date" in off and sub["date"].casefold() != off["date"].casefold():
            diffs.append(
                FactualDifference(
                    category="header_date",
                    label="Header Issue Date",
                    official_value=off["date"],
                    submitted_value=sub["date"],
                    summary=f"Header date mismatch: official lists '{off['date']}', submitted states '{sub['date']}'.",
                )
            )
        elif "date" not in off:
            diffs.append(
                FactualDifference(
                    category="header_date",
                    label="Header Issue Date",
                    official_value="Not present",
                    submitted_value=sub["date"],
                    summary=f"Submission adds header date '{sub['date']}' absent from the official notice.",
                )
            )

    if "issuer" in sub:
        off_iss = off.get("issuer")
        if off_iss and sub["issuer"].casefold() != off_iss.casefold():
            diffs.append(
                FactualDifference(
                    category="header_issuer",
                    label="Header Issuer / Department",
                    official_value=off_iss,
                    submitted_value=sub["issuer"],
                    summary=f"Header issuer mismatch: official lists '{off_iss}', submitted claims '{sub['issuer']}'.",
                )
            )
        elif not off_iss:
            diffs.append(
                FactualDifference(
                    category="header_issuer",
                    label="Header Issuer / Department",
                    official_value="Not present",
                    submitted_value=sub["issuer"],
                    summary=f"Submission adds issuer header '{sub['issuer']}' absent from the official notice.",
                )
            )

    if "subject" in sub:
        off_subj = off.get("subject")
        if off_subj and sub["subject"].casefold() != off_subj.casefold():
            diffs.append(
                FactualDifference(
                    category="header_subject",
                    label="Header Subject / Title",
                    official_value=off_subj,
                    submitted_value=sub["subject"],
                    summary=f"Header subject mismatch: official title/subject is '{off_subj}', submitted claims '{sub['subject']}'.",
                )
            )
        elif not off_subj:
            if re.search(
                r"\b(?:cancel(?:led|ed|lation)?|waiv(?:ed|er)|do\s+not\s+pay|fee|postpon|reschedul|closed|holiday|suspended)\b",
                sub["subject"],
                re.IGNORECASE,
            ):
                diffs.append(
                    FactualDifference(
                        category="header_subject",
                        label="Header Subject / Title",
                        official_value="Not present",
                        submitted_value=sub["subject"],
                        summary=f"Submission adds subject header '{sub['subject']}' absent from the official notice.",
                    )
                )

    if "reference_no" in sub:
        off_ref = off.get("reference_no")
        if off_ref and re.sub(r"[^A-Z0-9]", "", sub["reference_no"].upper()) != re.sub(r"[^A-Z0-9]", "", off_ref.upper()):
            diffs.append(
                FactualDifference(
                    category="header_reference_no",
                    label="Header Reference No.",
                    official_value=off_ref,
                    submitted_value=sub["reference_no"],
                    summary=f"Header reference mismatch: official lists '{off_ref}', submitted cites '{sub['reference_no']}'.",
                )
            )

    return diffs


def compare_structured_facts(
    official_text: str,
    submitted_text: str,
    *,
    official_title: str | None = None,
    official_issuer: str | None = None,
    submitted_issuer: str | None = None,
) -> list[FactualDifference]:
    """Extract and compare critical notice facts across two notices.

    Only strips scraper wrapper lines from the official notice; never strips
    headers from the student's submission.
    """
    p_body = strip_scraper_wrappers(official_text or "")
    h_body = submitted_text or ""
    diffs: list[FactualDifference] = compare_header_fields(
        official_text or "",
        submitted_text or "",
        official_title=official_title,
        official_issuer=official_issuer,
    )

    # 1. Dates in body
    p_dates = extract_full_dates(p_body)
    h_dates = extract_full_dates(h_body)
    if p_dates and h_dates and dates_conflict(p_dates, h_dates):
        p_s, h_s = _format_dates(p_dates), _format_dates(h_dates)
        diffs.append(
            FactualDifference(
                category="dates",
                label="Dates / Deadlines",
                official_value=p_s,
                submitted_value=h_s,
                summary=f"Date conflict: official lists {p_s}, whereas submitted copy states {h_s}.",
            )
        )

    # 2. Fees / monetary amounts / percentages
    p_amounts = {_normalize_amount_token(m.group(0)) for m in _AMOUNT_PERCENT_RE.finditer(p_body)}
    h_amounts = {_normalize_amount_token(m.group(0)) for m in _AMOUNT_PERCENT_RE.finditer(h_body)}
    if (p_amounts and h_amounts and p_amounts != h_amounts) or (not p_amounts and h_amounts):
        p_pct = {a for a in p_amounts if a.endswith("%")}
        h_pct = {a for a in h_amounts if a.endswith("%")}
        p_money = p_amounts - p_pct
        h_money = h_amounts - h_pct
        if (
            (not p_money and h_money)
            or (p_pct and h_pct and p_pct != h_pct)
            or (p_money and h_money and p_money != h_money)
        ):
            diffs.append(
                FactualDifference(
                    category="fees",
                    label="Fee / Monetary / Percentage",
                    official_value=", ".join(sorted(p_amounts)) if p_amounts else "Not specified",
                    submitted_value=", ".join(sorted(h_amounts)),
                    summary=f"Fee/percentage mismatch: official {sorted(p_amounts) if p_amounts else 'none'} vs submitted {sorted(h_amounts)}.",
                )
            )

    # 3. Examination / event times
    p_times = extract_times(p_body)
    h_times = extract_times(h_body)
    if (p_times and h_times and p_times != h_times) or (not p_times and h_times):
        diffs.append(
            FactualDifference(
                category="times",
                label="Examination / Event Time",
                official_value=", ".join(sorted(p_times)) if p_times else "Not specified",
                submitted_value=", ".join(sorted(h_times)),
                summary=f"Time mismatch: official {sorted(p_times) if p_times else 'none'} vs submitted {sorted(h_times)}.",
            )
        )

    # 4. Rooms / halls / venues (detect set changes, additions, and swapped route/order direction)
    p_venue_seq = extract_venue_sequence(p_body)
    h_venue_seq = extract_venue_sequence(h_body)
    p_venues = set(p_venue_seq)
    h_venues = set(h_venue_seq)
    if (p_venues and h_venues and p_venues != h_venues) or (not p_venues and h_venues):
        diffs.append(
            FactualDifference(
                category="venues",
                label="Room / Venue",
                official_value=", ".join(sorted(p_venues)) if p_venues else "Not specified",
                submitted_value=", ".join(sorted(h_venues)),
                summary=f"Venue/room mismatch: official {', '.join(sorted(p_venues)) if p_venues else 'none'} vs submitted {', '.join(sorted(h_venues))}.",
            )
        )
    elif len(p_venue_seq) >= 2 and p_venue_seq != h_venue_seq:
        diffs.append(
            FactualDifference(
                category="venue_direction",
                label="Route / Venue Sequence",
                official_value=" -> ".join(p_venue_seq),
                submitted_value=" -> ".join(h_venue_seq),
                summary=f"Route or venue order mismatch: official '{' -> '.join(p_venue_seq)}' vs submitted '{' -> '.join(h_venue_seq)}'.",
            )
        )

    # 5. Course codes
    p_codes = extract_course_codes(p_body)
    h_codes = extract_course_codes(h_body)
    if (p_codes and h_codes and p_codes != h_codes) or (not p_codes and h_codes):
        diffs.append(
            FactualDifference(
                category="course_codes",
                label="Course Code",
                official_value=", ".join(sorted(p_codes)) if p_codes else "Not specified",
                submitted_value=", ".join(sorted(h_codes)),
                summary=f"Course code mismatch: official {sorted(p_codes) if p_codes else 'none'} vs submitted {sorted(h_codes)}.",
            )
        )

    # 6. Academic year / semester
    p_terms = extract_academic_terms(official_text or "")
    h_terms = extract_academic_terms(submitted_text or "")
    if (p_terms and h_terms and p_terms != h_terms) or (not p_terms and h_terms):
        diffs.append(
            FactualDifference(
                category="academic_term",
                label="Academic Year / Semester",
                official_value=", ".join(sorted(p_terms)) if p_terms else "Not specified",
                submitted_value=", ".join(sorted(h_terms)),
                summary=f"Academic year/semester mismatch: official {sorted(p_terms) if p_terms else 'none'} vs submitted {sorted(h_terms)}.",
            )
        )

    # 7. Reference / circular / order numbers
    p_refs = extract_reference_numbers(official_text or "")
    h_refs = extract_reference_numbers(submitted_text or "")
    if p_refs and h_refs and p_refs != h_refs:
        diffs.append(
            FactualDifference(
                category="reference_no",
                label="Reference / Order No.",
                official_value=", ".join(sorted(p_refs)),
                submitted_value=", ".join(sorted(h_refs)),
                summary=f"Reference number mismatch: official {sorted(p_refs)} vs submitted {sorted(h_refs)}.",
            )
        )

    # 8. Departments / issuer mismatch
    p_depts = extract_departments(p_body)
    h_depts = extract_departments(h_body)
    if p_depts and h_depts and p_depts != h_depts:
        diffs.append(
            FactualDifference(
                category="department",
                label="Department",
                official_value=", ".join(sorted(p_depts)),
                submitted_value=", ".join(sorted(h_depts)),
                summary=f"Department mismatch: official {sorted(p_depts)} vs submitted {sorted(h_depts)}.",
            )
        )
    if official_issuer and submitted_issuer:
        oi = " ".join(official_issuer.lower().split())
        si = " ".join(submitted_issuer.lower().split())
        if oi != si and oi not in si and si not in oi:
            diffs.append(
                FactualDifference(
                    category="issuer",
                    label="Issuing Authority",
                    official_value=official_issuer,
                    submitted_value=submitted_issuer,
                    summary=f"Issuer mismatch: official '{official_issuer}' vs submitted '{submitted_issuer}'.",
                )
            )

    # 9. Status flips (open vs closed, postponed vs cancelled, online vs offline)
    for status_name, pat_a, pat_b in _STATUS_PAIRS:
        p_a, p_b = bool(pat_a.search(p_body)), bool(pat_b.search(p_body))
        h_a, h_b = bool(pat_a.search(h_body)), bool(pat_b.search(h_body))
        if (p_a and h_b and not p_b) or (p_b and h_a and not p_a):
            diffs.append(
                FactualDifference(
                    category=status_name,
                    label="Notice Status / Action",
                    official_value="Postponed/Open/Online" if p_a else "Cancelled/Closed/Offline",
                    submitted_value="Cancelled/Closed/Offline" if h_b else "Postponed/Open/Online",
                    summary=f"Conflicting {status_name.replace('_', ' ')} between official notice and submitted copy.",
                )
            )

    # 9b. Free vs paid / fee-required polarity
    p_free, p_paid = bool(_FEE_FREE_RE.search(p_body)), bool(_FEE_PAID_RE.search(p_body))
    h_free, h_paid = bool(_FEE_FREE_RE.search(h_body)), bool(_FEE_PAID_RE.search(h_body))
    if (p_free and h_paid and not p_paid) or (p_paid and h_free and not p_free):
        diffs.append(
            FactualDifference(
                category="fee_requirement",
                label="Fee Requirement (Free vs Paid)",
                official_value="Free / waived" if p_free else "Paid / fee applicable",
                submitted_value="Paid / fee applicable" if h_paid else "Free / waived",
                summary="Conflicting fee obligation: official vs submitted copy disagrees on whether service is free or paid.",
            )
        )

    # 10. Per-clause negation, modality, and numeric edits on aligned sentences
    p_sents = _sentence_split(p_body)
    h_sents = _sentence_split(h_body)
    for s_h in h_sents:
        h_toks = unicode_tokens(s_h)
        best_s_p = None
        best_sim = 0.0
        for s_p in p_sents:
            p_toks = unicode_tokens(s_p)
            sim = len(p_toks & h_toks) / max(1, len(p_toks | h_toks))
            if sim > best_sim:
                best_sim = sim
                best_s_p = s_p
        if best_s_p is None or best_sim < 0.30:
            if (
                len(h_toks) >= 3
                and p_sents
                and best_sim < 0.35
                and _ADDED_POLICY_CUE_RE.search(s_h)
            ):
                diffs.append(
                    FactualDifference(
                        category="added_clause",
                        label="Added Policy / Instruction",
                        official_value="Not present in official notice",
                        submitted_value=s_h[:140],
                        summary=f"Submitted copy adds an unverified policy/action clause: '{s_h[:90]}'.",
                    )
                )
                break
            continue
        p_neg = bool(_NEGATION_RE.search(re.sub(r"\bno\s+later\s+than\b", "before", best_s_p, flags=re.IGNORECASE)))
        h_neg = bool(_NEGATION_RE.search(re.sub(r"\bno\s+later\s+than\b", "before", s_h, flags=re.IGNORECASE)))
        if p_neg != h_neg:
            diffs.append(
                FactualDifference(
                    category="negation",
                    label="Negation / Policy Flip",
                    official_value=best_s_p[:140],
                    submitted_value=s_h[:140],
                    summary=f"Altered negation in matching clause: official '{best_s_p[:90]}' vs submitted '{s_h[:90]}'.",
                )
            )
            break
        p_pos_mod = bool(_MODALITY_POS_RE.search(best_s_p))
        p_neg_mod = bool(_MODALITY_NEG_RE.search(best_s_p))
        h_pos_mod = bool(_MODALITY_POS_RE.search(s_h))
        h_neg_mod = bool(_MODALITY_NEG_RE.search(s_h))
        if (p_pos_mod != h_pos_mod or p_neg_mod != h_neg_mod) and (
            (p_pos_mod and h_neg_mod) or (p_neg_mod and h_pos_mod)
        ):
            diffs.append(
                FactualDifference(
                    category="modality",
                    label="Mandatory vs Optional / Eligibility",
                    official_value=best_s_p[:140],
                    submitted_value=s_h[:140],
                    summary=f"Altered requirement in matching clause: official '{best_s_p[:90]}' vs submitted '{s_h[:90]}'.",
                )
            )
            break
        p_c_times = extract_times(best_s_p)
        h_c_times = extract_times(s_h)
        if p_c_times and h_c_times and p_c_times != h_c_times:
            diffs.append(
                FactualDifference(
                    category="times",
                    label="Event / Schedule Time Binding",
                    official_value=", ".join(sorted(p_c_times)),
                    submitted_value=", ".join(sorted(h_c_times)),
                    summary=(
                        f"Conflicting time bound to event in matching clause: "
                        f"official '{best_s_p[:85]}' vs submitted '{s_h[:85]}'."
                    ),
                )
            )
            break
        p_nums = {
            tok for tok in re.findall(r"\b\d+(?:\.\d+)?%?\b", _strip_canonical_times(best_s_p))
            if not re.fullmatch(r"20\d{2}", tok)
        }
        h_nums = {
            tok for tok in re.findall(r"\b\d+(?:\.\d+)?%?\b", _strip_canonical_times(s_h))
            if not re.fullmatch(r"20\d{2}", tok)
        }
        if p_nums and h_nums and p_nums != h_nums:
            diffs.append(
                FactualDifference(
                    category="numeric",
                    label="Numeric Value",
                    official_value=", ".join(sorted(p_nums)),
                    submitted_value=", ".join(sorted(h_nums)),
                    summary=f"Altered numeric values ({sorted(p_nums)} vs {sorted(h_nums)}) in matching clause.",
                )
            )
            break

        # Temporal direction flip in aligned clause (e.g. "by 09:00 AM" vs "after 09:00 AM" / "starting at 09:00 AM")
        p_t_before, p_t_after = bool(_TEMPORAL_BEFORE_RE.search(best_s_p)), bool(_TEMPORAL_AFTER_RE.search(best_s_p))
        h_t_before, h_t_after = bool(_TEMPORAL_BEFORE_RE.search(s_h)), bool(_TEMPORAL_AFTER_RE.search(s_h))
        if (p_t_before and h_t_after and not h_t_before) or (p_t_after and h_t_before and not h_t_after):
            diffs.append(
                FactualDifference(
                    category="temporal_direction",
                    label="Timing / Deadline Rule",
                    official_value=best_s_p[:140],
                    submitted_value=s_h[:140],
                    summary=f"Altered timing direction in matching clause: official '{best_s_p[:90]}' vs submitted '{s_h[:90]}'.",
                )
            )
            break

        # Event lifecycle direction flip (e.g. "examination starts" vs "examination ends")
        p_start, p_end = bool(_EVENT_START_RE.search(best_s_p)), bool(_EVENT_END_RE.search(best_s_p))
        h_start, h_end = bool(_EVENT_START_RE.search(s_h)), bool(_EVENT_END_RE.search(s_h))
        if (p_start and not h_start and h_end) or (p_end and not h_end and h_start):
            diffs.append(
                FactualDifference(
                    category="event_direction",
                    label="Schedule Boundary / Event Action",
                    official_value=best_s_p[:140],
                    submitted_value=s_h[:140],
                    summary=f"Conflicting event timing action in matching clause: official '{best_s_p[:90]}' vs submitted '{s_h[:90]}'.",
                )
            )
            break

        # Audience / eligibility scope flip (e.g. "all students" vs "postgraduate students" / "first-year students only")
        p_univ, p_restr = bool(_SCOPE_UNIVERSAL_RE.search(best_s_p)), bool(_SCOPE_RESTRICTED_RE.search(best_s_p))
        h_univ, h_restr = bool(_SCOPE_UNIVERSAL_RE.search(s_h)), bool(_SCOPE_RESTRICTED_RE.search(s_h))
        p_cohorts = {m.group(1).lower() for m in _SCOPE_COHORT_NOUN_RE.finditer(best_s_p)} - {"the", "all", "every", "for", "of", "to"}
        h_cohorts = {m.group(1).lower() for m in _SCOPE_COHORT_NOUN_RE.finditer(s_h)} - {"the", "all", "every", "for", "of", "to"}
        if (p_univ and (h_restr or (not h_univ and h_cohorts))) or (p_restr and h_univ) or (p_cohorts != h_cohorts and (p_univ or h_univ or (p_cohorts and h_cohorts))):
            diffs.append(
                FactualDifference(
                    category="scope",
                    label="Eligibility / Audience Scope",
                    official_value=best_s_p[:140],
                    submitted_value=s_h[:140],
                    summary=f"Altered audience or scope in matching clause: official '{best_s_p[:90]}' vs submitted '{s_h[:90]}'.",
                )
            )
            break

        # Responsible actor / subject role shift in obligation clause (e.g. "Students must bring" vs "Invigilators must bring")
        p_roles = {r.lower().rstrip("s") for r in _ROLE_NOUN_RE.findall(best_s_p)}
        h_roles = {r.lower().rstrip("s") for r in _ROLE_NOUN_RE.findall(s_h)}
        if p_roles and h_roles and p_roles != h_roles and (_OBLIGATION_CLAUSE_RE.search(best_s_p) or _OBLIGATION_CLAUSE_RE.search(s_h)):
            diffs.append(
                FactualDifference(
                    category="actor_role",
                    label="Responsible Person / Role",
                    official_value=best_s_p[:140],
                    submitted_value=s_h[:140],
                    summary=f"Altered responsible role in matching clause: official '{best_s_p[:90]}' vs submitted '{s_h[:90]}'.",
                )
            )
            break

        # General material qualifier / obligation / document / campus change in aligned clause
        p_norm_clause = " ".join(_clause_meaningful_tokens(best_s_p))
        h_norm_clause = " ".join(_clause_meaningful_tokens(s_h))
        if h_norm_clause and h_norm_clause != p_norm_clause and h_norm_clause not in p_norm_clause:
            p_m_toks = _clause_meaningful_tokens(best_s_p)
            h_m_toks = _clause_meaningful_tokens(s_h)
            added_toks = _unmatched_meaningful_tokens(h_m_toks, p_m_toks)
            removed_toks = _unmatched_meaningful_tokens(p_m_toks, h_m_toks)
            changed_text = " ".join(added_toks + removed_toks)
            has_material_shift = bool(_MATERIAL_QUALIFIER_RE.search(changed_text)) or (
                bool(_OBLIGATION_CLAUSE_RE.search(best_s_p) or _OBLIGATION_CLAUSE_RE.search(s_h))
                and len(added_toks) >= 2
            )
            if has_material_shift:
                diffs.append(
                    FactualDifference(
                        category="clause_diff",
                        label="Altered Clause / Requirement",
                        official_value=best_s_p[:140],
                        submitted_value=s_h[:140],
                        summary=(
                            f"Material wording change in matching clause: official '{best_s_p[:85]}' "
                            f"vs submitted '{s_h[:85]}'."
                        ),
                    )
                )
                break

    # 10b. Omitted material requirements when a full-length copy drops an official obligation/deadline sentence
    p_toks_total = unicode_tokens(p_body)
    h_toks_total = unicode_tokens(h_body)
    if (
        len(p_sents) >= 3
        and len(h_sents) >= 2
        and len(h_toks_total) >= 0.55 * max(1, len(p_toks_total))
        and not diffs
    ):
        for s_p in p_sents:
            if not (
                _OBLIGATION_CLAUSE_RE.search(s_p)
                or _MODALITY_POS_RE.search(s_p)
                or _MODALITY_NEG_RE.search(s_p)
                or _FEE_FREE_RE.search(s_p)
                or _FEE_PAID_RE.search(s_p)
                or _TIME_RE.search(s_p)
                or _AMOUNT_PERCENT_RE.search(s_p)
                or _SCOPE_UNIVERSAL_RE.search(s_p)
            ):
                continue
            p_toks = unicode_tokens(s_p)
            best_rev_sim = max(
                (len(p_toks & unicode_tokens(s_h)) / max(1, len(p_toks | unicode_tokens(s_h))) for s_h in h_sents),
                default=0.0,
            )
            if best_rev_sim < 0.45:
                diffs.append(
                    FactualDifference(
                        category="omitted_requirement",
                        label="Omitted Official Requirement",
                        official_value=s_p[:140],
                        submitted_value="Omitted from submitted copy",
                        summary=f"Submitted full copy omits an official requirement: '{s_p[:90]}'.",
                    )
                )
                break

    # 11. Added/altered contact email or URL absent from official notice
    p_contacts = {m.group(0).casefold().rstrip(".,;)") for m in _CONTACT_URL_EMAIL_RE.finditer(p_body)}
    h_contacts = {m.group(0).casefold().rstrip(".,;)") for m in _CONTACT_URL_EMAIL_RE.finditer(h_body)}
    extra_contacts = sorted(h_contacts - p_contacts)
    if extra_contacts and len(unicode_tokens(p_body)) >= 5:
        diffs.append(
            FactualDifference(
                category="contact",
                label="Contact / Link",
                official_value=", ".join(sorted(p_contacts)) if p_contacts else "Not specified",
                submitted_value=", ".join(extra_contacts),
                summary=f"Unverified contact email or URL in submitted copy: {', '.join(extra_contacts)}.",
            )
        )

    return diffs
