"""Comparison (module 4, design.md section 7).

- Candidate retrieval: filter official notices by institution/audience when
  known, rank by token overlap, take top-K (K=5).
- ``classify_submission``: run the configured ComparisonModel against the best
  candidate, apply confidence gating (below ``FINALSAY_CONFIDENCE_THRESHOLD`` ->
  label forced to 'unresolved' and a ``review_case`` created), then persist a
  ``relation_edge`` with label, confidence, rationale, model name and status.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from finalsay.config import get_settings
from finalsay.models import Notice, NoticeDocumentExtraction, RelationEdge, ReviewCase
from finalsay.models_iface.comparison_model import ComparisonModel, get_comparison_model

TOP_K = 5
_REVISION_TITLE_RE = re.compile(
    r"\b(?:revised|revision|corrigendum|correction|corrected|amended|amendment|updated|update)\b",
    re.IGNORECASE,
)
_UPDATE_TITLE_RE = re.compile(
    r"\b(?:revised|revision|corrigendum|correction|corrected|amended|amendment|"
    r"updated|update|extended|extension|postponed|postponement|rescheduled|"
    r"cancelled|canceled|superseded)\b",
    re.IGNORECASE,
)


def _tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    return {t for t in re.findall(r"[a-z0-9\u0900-\u097f\u0a00-\u0a7f]+", text.lower()) if len(t) > 2}


def extraction_snapshot_sha256(
    notice: Notice | None,
    *,
    extractions: list[NoticeDocumentExtraction] | None = None,
) -> str | None:
    """Compute a deterministic digest of usable document extractions for a candidate notice."""
    if notice is None:
        return None
    items = extractions if extractions is not None else list(getattr(notice, "document_extractions", None) or ())
    parts: list[str] = []
    for ext in items:
        if getattr(ext, "extraction_quality", "") == "unavailable":
            continue
        text = getattr(ext, "extracted_text", None) or ""
        if not text:
            continue
        text_sha = getattr(ext, "extracted_text_sha256", None) or hashlib.sha256(text.encode("utf-8")).hexdigest()
        parts.append(f"{getattr(ext, 'source_url', '') or ''}:{text_sha}")
    if not parts:
        return ""
    parts.sort()
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _overlap(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _submission_text(notice: Notice) -> str:
    parts = [
        notice.title or "",
        notice.issuer or "",
        notice.action or "",
        notice.redacted_text or "",
        getattr(notice, "supplemental_extracted_text", "") or "",
    ]
    return "\n".join(p for p in parts if p)


_TITLE_TOPIC_STOPWORDS = {
    "a", "an", "and", "as", "by", "date", "dated", "examination", "exam",
    "extended", "extension", "filling", "for", "form", "from", "in", "is",
    "last", "notice", "notification", "of", "on", "or", "reg", "regarding",
    "subject", "student", "students", "the", "to", "up", "upto", "with",
}

_SEMESTER_RE = re.compile(r"\b(even|odd)\s*(?:semester|sem)\b", re.IGNORECASE)
_ACADEMIC_YEAR_RE = re.compile(r"(?<!\d[-/])\b(20\d{2})\s*[-–/]\s*(\d{2,4})\b(?!\s*[-–/]\s*\d{1,2}\b)")
_ACADEMIC_LEVEL_RE = re.compile(
    r"\b(1st|2nd|3rd|4th|first|second|third|fourth)(?:\s*-\s*|\s+)year\b",
    re.IGNORECASE,
)
_DEADLINE_INTENT_RE = re.compile(
    r"\b(deadline|due\s+date|last\s+date|payment\s+(?:due|closes|deadline)|"
    r"pay(?:ment)?\s+by|closes\s+on)\b", re.IGNORECASE
)
_DATE_RANGE_RE = re.compile(
    r"\b(?P<first>\d{1,2})\s+(?P<month1>[A-Za-z]{3,9})\s*"
    r"(?:to|through|[-–—])\s*(?P<second>\d{1,2})\s+(?P<month2>[A-Za-z]{3,9})"
    r"(?:\s*,?\s*(?P<year>20\d{2}))?\b",
    re.IGNORECASE,
)
_SAME_MONTH_RANGE_RE = re.compile(
    r"\b(?P<first>\d{1,2})\s*(?:to|through|[-–—])\s*"
    r"(?P<second>\d{1,2})\s+(?P<month>[A-Za-z]{3,9})"
    r"(?:\s*,?\s*(?P<year>20\d{2}))?\b",
    re.IGNORECASE,
)


def _likely_typed_claim(notice: Notice) -> bool:
    """Distinguish short sentence-like claims from pasted/uploaded notices."""
    if (notice.source_url or "").startswith("seed://"):
        return False
    submission_mode = getattr(notice, "submission_mode", "legacy")
    if submission_mode == "claim":
        return True
    if submission_mode == "document":
        return False
    from finalsay.services.extraction import looks_like_typed_claim

    return looks_like_typed_claim(notice.redacted_text, title=notice.title)


def _claim_context_score(submission: Notice, official: Notice) -> tuple[float, bool]:
    """Add domain, period, category and date-role signals to embedding rank.

    This is a ranking supplement, not a hard-coded institution rule. In
    particular, a relevant official title can rescue a candidate just below
    the embedding cutoff when the body contains the requested activity.
    """
    query = _submission_text(submission).casefold()
    content = "\n".join(
        part for part in (
            official.title or "", official.action or "", official.redacted_text or "",
            getattr(official, "supplemental_extracted_text", "") or "",
        ) if part
    ).casefold()
    title = (official.title or "").casefold()
    score = 0.0
    has_topic = False

    # Activity terms keep related but different processes (for example room
    # allotment vs retention) from tying solely on shared institution words.
    topic_groups = (
        ("hostel", ("hostel", "accommodation", "residential")),
        ("retention", ("retention", "retain", "checkout", "check-out", "vacated")),
        ("allotment", ("allotment", "allocation", "room booking")),
        ("fee", ("fee", "payment", "pay")),
        ("examination", ("examination", "exam", "timetable", "date sheet")),
        ("admission", ("admission", "enrolment", "enrollment", "application")),
        ("scholarship", ("scholarship", "fellowship", "stipend")),
    )
    query_groups = {key for key, terms in topic_groups if any(term in query for term in terms)}
    for key, terms in topic_groups:
        if key in query_groups and any(term in content for term in terms):
            score += 0.12
            has_topic = True

    if "hostel" in query_groups:
        query_retention = any(term in query for term in ("retention", "retain", "checkout", "check-out"))
        query_allotment = any(term in query for term in ("allotment", "allocation", "room booking"))
        if query_retention:
            score += 0.24 if any(term in title for term in ("retention", "retain", "checkout")) else 0
            if "allotment" in title and not query_allotment:
                score -= 0.20
        if query_allotment:
            score += 0.24 if any(term in title for term in ("allotment", "allocation", "room booking")) else 0
            if "retention" in title and not query_retention:
                score -= 0.20
        # If the claim asks about fees and the source title identifies a
        # retention/fee process, prefer it over a broad allotment circular.
        if "fee" in query_groups and "payment" in query and "retention" in title:
            score += 0.30
        if _UPDATE_TITLE_RE.search(title) and "fee" in query_groups and "hostel" in query_groups and "hostel" in title:
            # A newer extension/correction about the same fee process should
            # outrank the untouched original schedule when the claim is about
            # the current deadline.
            score += 0.34

    query_level = _ACADEMIC_LEVEL_RE.search(query)
    if query_level:
        level = query_level.group(1).casefold()
        alternatives = {
            "1st": ("1st", "first"), "first": ("1st", "first"),
            "2nd": ("2nd", "second"), "second": ("2nd", "second"),
            "3rd": ("3rd", "third"), "third": ("3rd", "third"),
            "4th": ("4th", "fourth"), "fourth": ("4th", "fourth"),
        }[level]
        found_level = any(re.search(rf"\b{word}(?:\s*-\s*|\s+)year\b", content) for word in alternatives)
        score += 0.14 if found_level else -0.12
        if re.search(r"\b(?:ug|undergraduate)\b", query):
            score += 0.10 if re.search(r"\b(?:ug|undergraduate)\b", content) else -0.08
        if re.search(r"\b(?:pg|postgraduate)\b", query):
            score += 0.10 if re.search(r"\b(?:pg|postgraduate)\b", content) else -0.08

    query_semester = _SEMESTER_RE.search(query)
    if query_semester:
        expected = query_semester.group(1).casefold()
        observed = {match.group(1).casefold() for match in _SEMESTER_RE.finditer(content)}
        score += 0.18 if expected in observed else (-0.30 if observed else -0.08)
    query_year = _ACADEMIC_YEAR_RE.search(query)
    if query_year:
        expected = query_year.group(0).replace("–", "-").replace("/", "-")
        observed_years = {
            match.group(0).replace("–", "-").replace("/", "-")
            for match in _ACADEMIC_YEAR_RE.finditer(content)
        }
        # Normalize 2026-27 and 2026-2027 to a common prefix.
        def year_key(value: str) -> str:
            parts = re.split(r"[-/]", value.replace("–", "-"))
            return f"{parts[0]}-{parts[1][-2:]}"
        score += 0.18 if any(year_key(value) == year_key(expected) for value in observed_years) else (-0.30 if observed_years else -0.08)

    query_dates = _dates_in_text(query)
    if _DEADLINE_INTENT_RE.search(query):
        has_relevant_deadline = bool(_dated_schedule_facts(official).get("deadline"))
        score += 0.10 if has_relevant_deadline else 0
        # A candidate containing the claimed date in its body is modest support;
        # the later claim verifier still checks its semantic role/category.
        if query_dates and any(date_value in _dates_in_text(content) for date_value in query_dates):
            score += 0.04

    return score, has_topic


def _dates_in_text(text: str) -> set[tuple[int, int, int | None]]:
    from finalsay.models_iface.semantic_model import _date_values

    return _date_values(text)


def _candidate_conflicts_with_claim(submission: Notice, official: Notice) -> bool:
    """Exclude candidates that conflict with explicit claim scope or process."""
    if not _likely_typed_claim(submission):
        return False
    claim = _submission_text(submission).casefold()
    content = "\n".join(
        part for part in (
            official.title or "", official.action or "", official.redacted_text or "",
            getattr(official, "supplemental_extracted_text", "") or "",
        ) if part
    ).casefold()
    title = (official.title or "").casefold()

    semester = _SEMESTER_RE.search(claim)
    if semester:
        observed = {match.group(1).casefold() for match in _SEMESTER_RE.finditer(content)}
        if observed and semester.group(1).casefold() not in observed:
            return True
    year = _ACADEMIC_YEAR_RE.search(claim)
    if year:
        def year_key(value: str) -> str:
            parts = re.split(r"[-/]", value.replace("–", "-"))
            return f"{parts[0]}-{parts[1][-2:]}"
        observed = {year_key(match.group(0)) for match in _ACADEMIC_YEAR_RE.finditer(content)}
        if observed and year_key(year.group(0)) not in observed:
            return True
    level = _ACADEMIC_LEVEL_RE.search(claim)
    if level:
        words = {
            "1st": ("1st", "first"), "first": ("1st", "first"),
            "2nd": ("2nd", "second"), "second": ("2nd", "second"),
            "3rd": ("3rd", "third"), "third": ("3rd", "third"),
            "4th": ("4th", "fourth"), "fourth": ("4th", "fourth"),
        }[level.group(1).casefold()]
        if re.search(r"\b(?:ug|undergraduate)\b", claim):
            scoped = re.search(r"\b(?:ug|undergraduate|tslas|sls)\b", content)
        elif re.search(r"\b(?:pg|postgraduate)\b", claim):
            scoped = re.search(r"\b(?:pg|postgraduate|phd)\b", content)
        else:
            scoped = None
        if scoped and not any(re.search(rf"\b{word}(?:\s*-\s*|\s+)year\b", content) for word in words):
            return True

    # A hostel payment deadline in a retention claim is not interchangeable
    # with the room-allotment fee/booking process.
    if (
        "hostel" in claim
        and "fee" in claim
        and _DEADLINE_INTENT_RE.search(claim)
        and "allotment" in title
        and "retention" not in title
        and not re.search(r"\b(?:allotment|allocation|room booking)\b", claim)
    ):
        return True
    return False


def _category_deadline_evidence(notice: Notice, claim: str) -> tuple[str | None, set[tuple[int, int, int | None]]]:
    """Find schedule dates adjacent to the claimed study-year category."""
    level_match = _ACADEMIC_LEVEL_RE.search(claim)
    if not level_match:
        return None, set()
    alternatives = {
        "1st": ("1st", "first"), "first": ("1st", "first"),
        "2nd": ("2nd", "second"), "second": ("2nd", "second"),
        "3rd": ("3rd", "third"), "third": ("3rd", "third"),
        "4th": ("4th", "fourth"), "fourth": ("4th", "fourth"),
    }[level_match.group(1).casefold()]
    body = "\n".join(part for part in (
        notice.title or "", notice.action or "", notice.redacted_text or "",
        getattr(notice, "supplemental_extracted_text", "") or "",
    ) if part)
    lines = [re.sub(r"\s+", " ", line).strip() for line in body.splitlines()]
    category_lines = [
        index for index, line in enumerate(lines)
        if any(re.search(rf"\b{word}\s+year\b", line, re.IGNORECASE) for word in alternatives)
    ]
    if not category_lines:
        return None, set()

    wants_ug = bool(re.search(r"\b(?:ug|undergraduate)\b", claim, re.IGNORECASE))
    wants_pg = bool(re.search(r"\b(?:pg|postgraduate)\b", claim, re.IGNORECASE))
    best: tuple[int, str, set[tuple[int, int, int | None]]] | None = None
    for index in category_lines:
        category_line = lines[index]
        if wants_ug and not re.search(r"\b(?:ug|undergraduate)\b", category_line, re.IGNORECASE):
            # Permit combined UG/TSLAS labels, but not PG-only table rows.
            if not re.search(r"\b(?:ug|tslas|sls)\b", category_line, re.IGNORECASE):
                continue
        if wants_pg and not re.search(r"\b(?:pg|postgraduate|phd)\b", category_line, re.IGNORECASE):
            continue
        dates: set[tuple[int, int, int | None]] = set()
        end = min(len(lines), index + 7)
        for later in range(index, end):
            if later > index and re.search(
                r"\b(?:\d(?:st|nd|rd|th)|first|second|third|fourth)\s+year\b|"
                r"\b(?:pg|postgraduate|phd)\b", lines[later], re.IGNORECASE,
            ):
                break
            ranges = list(_DATE_RANGE_RE.finditer(lines[later]))
            if ranges:
                # The first date range in the matched row is the primary
                # retention/payment window; e.g. the separate mess fee column
                # follows it and is not used for a hostel-fee claim.
                match = ranges[0]
                from finalsay.models_iface.semantic_model import _MONTHS
                m1 = _MONTHS.get(match.group("month1").lower())
                m2 = _MONTHS.get(match.group("month2").lower())
                if m1 and m2:
                    year = int(match.group("year")) if match.group("year") else None
                    dates.update({(m1, int(match.group("first")), year), (m2, int(match.group("second")), year)})
                    break
            else:
                compact_range = _SAME_MONTH_RANGE_RE.search(lines[later])
                if compact_range:
                    from finalsay.models_iface.semantic_model import _MONTHS
                    month = _MONTHS.get(compact_range.group("month").lower())
                    if month:
                        year = int(compact_range.group("year")) if compact_range.group("year") else None
                        dates.update({(month, int(compact_range.group("first")), year), (month, int(compact_range.group("second")), year)})
                        break
                # Also accept compact official schedules such as
                # ``15–25 November 2026`` or numeric DMY ranges.
                parsed_dates = sorted(_dates_in_text(lines[later]))
                if len(parsed_dates) >= 2:
                    if parsed_dates[-1][0] - parsed_dates[0][0] > 6:
                        parsed_dates.reverse()
                    dates.update(parsed_dates[:2])
                    break
                if len(parsed_dates) == 1 and re.search(
                    r"\b(?:deadline|due|last date|extended|extension|until|upto|up to|till|by)\b",
                    lines[later], re.IGNORECASE,
                ):
                    dates.add(parsed_dates[0])
                    break
        if dates:
            specificity = 2 if (wants_ug and re.search(r"\bug\b", category_line, re.I)) or (wants_pg and re.search(r"\bpg\b", category_line, re.I)) else 1
            candidate = (specificity, category_line, dates)
            if best is None or candidate[0] > best[0]:
                best = candidate
    if best is None:
        return None, set()
    return best[1], best[2]


def _claim_schedule_check(submission: Notice, official: Notice) -> tuple[str | None, str | None]:
    """Return an evidence-based verdict and short student-facing explanation."""
    if not _likely_typed_claim(submission):
        return None, None
    claim = submission.redacted_text or ""
    if not _DEADLINE_INTENT_RE.search(claim):
        return None, None
    official_text = "\n".join(
        part
        for part in (
            official.title or "",
            official.redacted_text or "",
            official.action or "",
            getattr(official, "supplemental_extracted_text", "") or "",
        )
        if part
    )
    semester = _SEMESTER_RE.search(claim)
    if semester:
        source_semesters = {match.group(1).casefold() for match in _SEMESTER_RE.finditer(official_text)}
        if source_semesters and semester.group(1).casefold() not in source_semesters:
            return None, None
    academic_year = _ACADEMIC_YEAR_RE.search(claim)
    if academic_year:
        expected_parts = re.split(r"[-/]", academic_year.group(0).replace("–", "-"))
        expected_key = f"{expected_parts[0]}-{expected_parts[1][-2:]}"
        source_keys = set()
        for match in _ACADEMIC_YEAR_RE.finditer(official_text):
            parts = re.split(r"[-/]", match.group(0).replace("–", "-"))
            source_keys.add(f"{parts[0]}-{parts[1][-2:]}")
        if source_keys and expected_key not in source_keys:
            return None, None
    category, official_dates = _category_deadline_evidence(official, claim)
    claimed_dates = _dates_in_text(claim)
    if not category or not official_dates or not claimed_dates:
        return None, None
    # For unqualified dates, compare month/day; the official schedule supplies
    # the year. Publication/reference dates never enter this category row.
    claim_md = {(month, day) for month, day, _year in claimed_dates}
    official_md = {(month, day) for month, day, _year in official_dates}
    if len(claim_md) != 1:
        return None, None
    claim_month_day = next(iter(claim_md))
    ordered_window = sorted(official_md)
    start = ordered_window[0]
    end = ordered_window[-1]
    # A schedule window can cross a year boundary (for example 21 December to
    # 2 January). Treat a large month wrap as a year boundary.
    if len(ordered_window) == 2 and end[0] - start[0] > 6:
        start, end = end, start
    within_window = (
        start <= claim_month_day <= end
        if start[0] <= end[0]
        else claim_month_day >= start or claim_month_day <= end
    )
    from finalsay.models_iface.semantic_model import _MONTHS
    month_names = {month: name.title() for name, month in _MONTHS.items() if len(name) > 3}
    ordered_dates = sorted(official_dates, key=lambda d: (d[2] or 0, d[0], d[1]))
    if len(ordered_dates) == 2 and ordered_dates[1][0] - ordered_dates[0][0] > 6 and (ordered_dates[0][2] or 0) == (ordered_dates[1][2] or 0):
        ordered_dates.reverse()
    observed = " to ".join(
        f"{day} {month_names.get(month, str(month))}{f' {year}' if year else ''}"
        for month, day, year in ordered_dates
    )
    category_scope = "The notice does not specify a girls-only rule." if re.search(r"\bgirls?\b", claim, re.I) and not re.search(r"\bgirls?\b", official_text, re.I) else ""
    claim_month, claim_day = claim_month_day
    year_by_date = {
        (month, day): year
        for month, day, year in official_dates
        if year is not None
    }
    explicit_claim_years = {year for _month, _day, year in claimed_dates if year is not None}
    explicit_claim_year = next(iter(explicit_claim_years)) if len(explicit_claim_years) == 1 else None
    official_final_year = year_by_date.get(end)
    claim_year = explicit_claim_year or year_by_date.get(claim_month_day) or official_final_year
    claim_date_text = f"{claim_day} {month_names.get(claim_month, str(claim_month))}{f' {claim_year}' if claim_year else ''}"
    final_date = f"{end[1]} {month_names.get(end[0], str(end[0]))}{f' {official_final_year}' if official_final_year else ''}"
    correct_year = not explicit_claim_year or not official_final_year or explicit_claim_year == official_final_year
    if claim_month_day == end and correct_year:
        summary = f"The official notice lists {observed} for {category}. {claim_date_text} is the last date in that window. {category_scope}".strip()
        return "consistent", summary
    if claim_month_day == end and not correct_year:
        summary = f"The official notice lists {final_date} as the last date for {category}; your claim says {claim_date_text}. The year does not match. {category_scope}".strip()
        return "contradictory", summary
    if within_window:
        summary = f"The official notice lists {observed} for {category}; its final date is {final_date}, not {claim_date_text}. {category_scope}".strip()
    else:
        summary = f"The official notice lists {observed} for {category}; {claim_date_text} is outside that window, which ends on {final_date}. {category_scope}".strip()
    return "contradictory", summary


def _title_topic_similarity(left: str | None, right: str | None) -> float:
    """Measure shared, discriminative title terms without generic notice words."""
    left_tokens = {
        token for token in re.findall(r"[a-z0-9]+", (left or "").casefold())
        if len(token) > 1 and token not in _TITLE_TOPIC_STOPWORDS
    }
    right_tokens = {
        token for token in re.findall(r"[a-z0-9]+", (right or "").casefold())
        if len(token) > 1 and token not in _TITLE_TOPIC_STOPWORDS
    }
    if not left_tokens or not right_tokens:
        return 0.0
    # Overlap coefficient tolerates a concise portal title matching a longer
    # subject heading while still penalizing unrelated audiences or semesters.
    return len(left_tokens & right_tokens) / min(len(left_tokens), len(right_tokens))


def _has_listing_only_evidence(notice: Notice) -> bool:
    """Return true when a match has no underlying source document text."""
    if getattr(notice, "supplemental_extracted_text", ""):
        return False
    if notice.extraction_quality in {"listing_only", "unextractable"}:
        return True
    return bool(
        notice.extraction_quality == "unknown"
        and re.search(r"^\s*official listing\s*:", notice.redacted_text or "", re.IGNORECASE | re.MULTILINE)
    )


def _dated_schedule_facts(notice: Notice) -> dict[str, set[tuple[int, int, int | None]]]:
    """Extract dates attached to comparable schedule/deadline statements.

    Publication and reference dates are intentionally ignored. This is a
    conservative integration guard for the dangerous case where the semantic
    model selects a shared scope sentence and misses conflicting dates in the
    actual schedule rows.
    """
    from finalsay.models_iface.semantic_model import _date_values

    facts: dict[str, set[tuple[int, int, int | None]]] = {}
    text = "\n".join(
        part
        for part in (
            notice.title,
            notice.action,
            notice.redacted_text or "",
            # A source PDF may be attached to a sparse portal listing. Include
            # those separately extracted pages in the safety check as well as
            # in semantic classification.
            getattr(notice, "supplemental_extracted_text", "") or "",
        )
        if part
    )
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    metadata_line = re.compile(
        r"^(?:published(?:\s+date)?|publication\s+date|ref(?:erence)?\s*(?:no|number)\b|dated\b|date\s*:)",
        re.IGNORECASE,
    )
    for index, line in enumerate(lines):
        if not line:
            continue
        if metadata_line.match(line):
            continue
        # PDF table extraction and OCR commonly put the row label on one line
        # and its value on the next. Inspect a narrow adjacent-line window,
        # while retaining line boundaries so dotted dates remain parseable.
        context = " ".join(
            adjacent
            for adjacent in lines[max(0, index - 1): min(len(lines), index + 2)]
            if adjacent and not metadata_line.match(adjacent)
        )
        lowered = context.casefold()
        if re.search(
            r"\b(?:last date|deadline|due date|extended|extension|late fee|fee submission|closing date)\b",
            lowered,
        ):
            key = "deadline"
        elif re.search(
            r"\b(?:commence|commencing|begins?|starts?|scheduled|will be held|take place|"
            r"examination|exam|test|registration|admission|counselling|counseling|convocation|revaluation)\b",
            lowered,
        ):
            key = "event"
        else:
            continue
        dates = _date_values(context)
        if dates:
            facts.setdefault(key, set()).update(dates)
    return facts


def _schedule_date_conflicts(
    left: Notice, right: Notice
) -> dict[str, tuple[set[tuple[int, int, int | None]], set[tuple[int, int, int | None]]]]:
    """Return category-specific schedule dates when both notices disagree."""
    from finalsay.services.fact_diff import dates_conflict

    left_facts = _dated_schedule_facts(left)
    right_facts = _dated_schedule_facts(right)
    return {
        key: (left_facts[key], right_facts[key])
        for key in left_facts.keys() & right_facts.keys()
        if dates_conflict(list(left_facts[key]), list(right_facts[key]))
    }


_OFFICIAL_REVISION_RE = re.compile(
    r"\b(?:postpon(?:ed|ement)?|reschedul(?:ed|ing)?|revised|revision|"
    r"new\s+date|instead\s+of|previously\s+scheduled|earlier\s+date|"
    r"supersed(?:e|es|ed|ing)|replac(?:e|es|ed|ing)\s+by|amend(?:ed|ment))\b",
    re.IGNORECASE,
)


def _official_revision_explains_conflict(
    official: Notice,
    submission: Notice,
    conflicts: dict[str, tuple[set[tuple[int, int, int | None]], set[tuple[int, int, int | None]]]],
) -> bool:
    """Check whether a readable current source explicitly revises submitted facts.

    A notice can mention the old and new schedule in separate sentences. NLI
    may select the shared old-date sentence and call the documents consistent;
    this guard uses the whole official body but only converts to superseded
    when there is both explicit revision language and conflicting schedule
    facts. A revision-style title alone is not sufficient evidence.
    """
    official_text = "\n".join(
        part for part in (
            official.action,
            official.redacted_text,
            getattr(official, "supplemental_extracted_text", ""),
        ) if part
    )
    official_body = "\n".join(
        line for line in official_text.splitlines()
        if not re.match(r"^\s*(?:subject|title)\s*:", line, re.IGNORECASE)
    )
    if not _OFFICIAL_REVISION_RE.search(official_body):
        return False

    for official_dates, submitted_dates in conflicts.values():
        if submitted_dates and official_dates - submitted_dates:
            return True
    return False


def _explicit_revision_title_match(submission: Notice, official: Notice) -> bool:
    """Prefer a portal's clearly marked revision over its original same-topic notice."""
    submission_title = submission.title or ""
    official_title = official.title or ""
    submission_base = _REVISION_TITLE_RE.sub(" ", submission_title)
    official_base = _REVISION_TITLE_RE.sub(" ", official_title)
    def normalize(value: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))

    return bool(
        normalize(submission_title)
        and _REVISION_TITLE_RE.search(official_title)
        and not _REVISION_TITLE_RE.search(submission_title)
        and normalize(submission_base)
        and normalize(submission_base) == normalize(official_base)
    )


def _revision_first(submission: Notice, candidates: list[Candidate]) -> list[Candidate]:
    """Prefer an explicit same-topic update to an older original notice.

    Portal titles often say "extended" or "postponed" instead of "revised".
    Such a notice should be considered before the original when its subject is
    demonstrably the same. A revision cue alone is not enough: the title-topic
    overlap prevents unrelated updates from jumping ahead of a stronger match.
    """

    def update_match(item: Candidate) -> bool:
        title_similarity = item.title_similarity or _title_topic_similarity(
            submission.title, item.notice.title
        )
        return bool(
            title_similarity >= 0.45
            and _UPDATE_TITLE_RE.search(item.notice.title or "")
        )

    def publication_order(item: Candidate) -> int:
        published_on = item.notice.published_on
        return published_on.toordinal() if published_on is not None else 0

    non_exact_top = max((c.score for c in candidates if not c.exact_match), default=0.0)
    exact_pub = max((publication_order(c) for c in candidates if c.exact_match), default=0)
    sub_ref = _normalize_ref_token(_notice_reference_no(submission))

    def same_subject_for_revision(item: Candidate) -> bool:
        if item.score >= max(0.25, non_exact_top * 0.75):
            return True
        if sub_ref:
            cand_ref = _normalize_ref_token(_notice_reference_no(item.notice))
            if cand_ref and cand_ref == sub_ref:
                return True
        return False

    return sorted(
        candidates,
        key=lambda item: (
            (
                _explicit_revision_title_match(submission, item.notice)
                and same_subject_for_revision(item)
                and publication_order(item) > exact_pub
            ),
            item.exact_match,
            update_match(item) and same_subject_for_revision(item),
            item.score,
            item.title_similarity or _title_topic_similarity(
                submission.title, item.notice.title
            ),
            publication_order(item),
        ),
        reverse=True,
    )


@dataclass
class Candidate:
    notice: Notice
    score: float
    semantic_similarity: float | None = None
    title_similarity: float = 0.0
    exact_match: bool = False
    lexical_fallback: bool = False


def retrieve_candidates(
    db: Session,
    submission: Notice,
    top_k: int = TOP_K,
    model: ComparisonModel | None = None,
) -> list[Candidate]:
    """Return top-K relevant official notices using semantic or lexical ranking."""
    if not submission.title and submission.redacted_text:
        # Older student submissions may predate the OCR-safe wrapped-subject
        # parser; recover the title from their already-redacted stored text.
        from finalsay.services.ingestion import _extract_title

        recovered_title = _extract_title(submission.redacted_text)
        if recovered_title:
            submission.title = recovered_title
    effective_submission_title = submission.title

    query = (
        select(Notice)
        .options(selectinload(Notice.fields))
        .where(
            Notice.kind == "official",
            Notice.is_current.is_(True),
            Notice.admin_status == "active",
            Notice.source_state == "active",
            Notice.id != submission.id,
        )
    )
    if submission.institution_id is not None:
        query = query.where(Notice.institution_id == submission.institution_id)

    officials = db.scalars(query).all()

    supplements: dict[int, list[str]] = {}
    if officials:
        supplement_query = (
            select(
                NoticeDocumentExtraction.notice_id,
                NoticeDocumentExtraction.extracted_text,
            )
            .join(Notice, Notice.id == NoticeDocumentExtraction.notice_id)
            .where(
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Notice.admin_status == "active",
                Notice.source_state == "active",
            )
        )
        if submission.institution_id is not None:
            supplement_query = supplement_query.where(
                Notice.institution_id == submission.institution_id
            )
        for notice_id, text in db.execute(supplement_query):
            supplements.setdefault(notice_id, []).append(text)
        for official in officials:
            official.supplemental_extracted_text = "\n".join(
                supplements.get(official.id, [])
            )

    from finalsay.services.retrieval_index import get_institution_index

    index = get_institution_index(submission.institution_id, officials, supplements)
    exact_id, tfidf_scores = index.query(
        submission.redacted_text or "",
        title=effective_submission_title,
    )

    model = model or get_comparison_model()
    semantic_ranker = getattr(model, "rank_candidates", None)
    semantic_rank_fallback = False
    if semantic_ranker is not None:
        try:
            ranked = semantic_ranker(submission, officials)
        except Exception as exc:  # offline model weights: preserve retrieval via lexical fallback
            from finalsay.models_iface.semantic_model import SemanticModelUnavailable

            if not isinstance(exc, SemanticModelUnavailable):
                raise
            ranked = None
            semantic_rank_fallback = True
        if ranked is not None:
            minimum = get_settings().semantic_candidate_threshold
            non_conflicting = [
                (notice, rank_score, similarity)
                for notice, rank_score, similarity in ranked
                if not _candidate_conflicts_with_claim(submission, notice)
            ]
            title_scores = {
                notice.id: _title_topic_similarity(effective_submission_title, notice.title)
                for notice, _rank_score, _similarity in non_conflicting
            }
            strong_title_matches = any(score >= 0.45 for score in title_scores.values())
            candidates = []
            for notice, rank_score, similarity in non_conflicting:
                title_similarity = title_scores[notice.id]
                context_score, has_topic = (
                    _claim_context_score(submission, notice)
                    if _likely_typed_claim(submission) else (0.0, False)
                )
                # A typed claim can have weaker whole-document embedding
                # similarity than a related but wrong process. Keep a source
                # when its topic/category/date context is strong, even if it is
                # just below the generic embedding threshold.
                tfidf_score = tfidf_scores.get(notice.id, 0.0)
                if similarity < minimum and title_similarity < 0.45 and tfidf_score < 0.25 and notice.id != exact_id and not (has_topic and context_score >= 0.22):
                    continue
                if strong_title_matches and title_similarity < 0.25 and tfidf_score < 0.35 and notice.id != exact_id:
                    continue
                # Hybrid score: combine embedding rank, TF-IDF 1-2 gram score, and title similarity.
                base_hybrid = 0.55 * rank_score + 0.45 * tfidf_score
                score = (
                    0.75 * base_hybrid + 0.25 * title_similarity
                    if title_similarity > 0
                    else base_hybrid
                )
                if notice.id == exact_id:
                    score = 1.0
                if _likely_typed_claim(submission):
                    score = max(0.0, score + context_score)
                candidates.append(
                    Candidate(
                        notice=notice,
                        score=score,
                        semantic_similarity=similarity,
                        title_similarity=title_similarity,
                        exact_match=(notice.id == exact_id),
                    )
                )
            return _revision_first(submission, candidates)[:top_k]

    sub_tokens = _tokens(_submission_text(submission))
    aud_tokens = _tokens(submission.audience)

    scored: list[Candidate] = []
    for official in officials:
        if _candidate_conflicts_with_claim(submission, official):
            continue
        tfidf_score = tfidf_scores.get(official.id, 0.0)
        lexical_score = tfidf_score if tfidf_score > 0.0 else _overlap(sub_tokens, _tokens(_submission_text(official)))
        title_similarity = _title_topic_similarity(effective_submission_title, official.title)
        score = 0.75 * lexical_score + 0.25 * title_similarity if title_similarity > 0 else lexical_score
        if official.id == exact_id:
            score = 1.0
        if _likely_typed_claim(submission):
            context_score, _has_topic = _claim_context_score(submission, official)
            score = max(0.0, score + context_score)
        if aud_tokens and _tokens(official.audience) & aud_tokens:
            score += 0.1  # small boost for matching audience
        scored.append(
            Candidate(
                notice=official,
                score=score,
                title_similarity=title_similarity,
                exact_match=(official.id == exact_id),
                lexical_fallback=semantic_rank_fallback,
            )
        )

    scored.sort(key=lambda c: c.score, reverse=True)
    return _revision_first(submission, scored)[:top_k]


_SIGNATURE_OR_SEAL_RE = re.compile(
    r"\b(?:sd/-|controller\s+of\s+examinations|authorized\s+signatory|"
    r"official\s+seal|university\s+seal|registrar(?:\s*\(evaluation\))?|"
    r"\[?(?:seal|stamp|signature)\]?)\b",
    re.IGNORECASE,
)
_UNOFFICIAL_LINK_RE = re.compile(
    r"(?:https?://)?(?:bit\.ly|tinyurl\.com|t\.co|rb\.gy|t\.me|chat\.whatsapp\.com|wa\.me)/\S+",
    re.IGNORECASE,
)
_PRIVATE_PAYMENT_RE = re.compile(
    r"(?:[\w.-]+@(?:okicici|okhdfcbank|okaxis|oksbi|ybl|paytm|ibl)\b|"
    r"\b(?:send|transfer|pay)\s+(?:fee|fees|amount)\s+(?:directly\s+)?via\s+"
    r"(?:upi|paytm|gpay|google\s+pay|phonepe|whatsapp)\b)",
    re.IGNORECASE,
)


def _notice_reference_no(notice: Notice | None) -> str | None:
    if notice is None:
        return None
    for field_row in getattr(notice, "fields", ()) or ():
        if field_row.field_name == "reference_no" and field_row.value:
            return field_row.value.strip()
    from finalsay.services.extraction import _extract_reference_no

    ref, _ = _extract_reference_no(notice.redacted_text or "")
    return ref


def _normalize_ref_token(value: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", value or "").upper()


def _detect_suspicious_manipulation_cues(text: str) -> list[str]:
    cues: list[str] = []
    if _UNOFFICIAL_LINK_RE.search(text):
        cues.append(
            "Contains shortened or messaging-group links (e.g., bit.ly, t.me, or WhatsApp invite) instead of an official portal URL."
        )
    if _PRIVATE_PAYMENT_RE.search(text):
        cues.append(
            "Contains direct UPI or personal wallet fee-transfer wording, which requires manual verification with the institution."
        )
    return cues


@dataclass
class ComparisonOutcome:
    edge: RelationEdge
    candidate: Notice | None
    label: str
    confidence: float
    rationale: str
    gated: bool
    review_case: ReviewCase | None
    evidence: list[str]
    candidate_score: float | None
    student_summary: str | None = None
    student_verdict: str = "NEEDS_MANUAL_VERIFICATION"
    verification_status: str = "Requires Manual Verification"
    authenticity_tier: str = "Unverified"
    suspicious_signals: list[str] = field(default_factory=list)
    missing_elements: list[str] = field(default_factory=list)
    duplicate_submission_id: int | None = None
    detected_differences: list[dict[str, str]] = field(default_factory=list)
    model_version: str | None = None
    model_requested: str | None = None
    model_used: str | None = None
    retrieval_mode: str | None = None
    semantic_ranking_succeeded: bool | None = None
    semantic_classification_succeeded: bool | None = None
    used_exact_match_shortcut: bool = False
    model_fallback_used: bool = False
    limitations: list[str] = field(default_factory=list)


def verification_audit_for(
    db: Session,
    submission: Notice,
    candidate: Notice | None,
    label: str,
    rationale: str | None,
    student_verdict: str,
    evidence: list[str] | None = None,
) -> tuple[str, str, list[str], list[str], int | None]:
    """Derive transparent audit signals strictly from stored records and comparison evidence."""
    status_map = {
        "CONFIRMED": "Verified / Likely Genuine",
        "CONTRADICTED": "Suspicious / Conflicts Detected",
        "PARTIALLY_SUPPORTED": "Requires Manual Verification",
        "NEEDS_MANUAL_VERIFICATION": "Requires Manual Verification",
        "NOT_FOUND": "Unverified / Insufficient Information",
    }
    verification_status = status_map.get(student_verdict, "Requires Manual Verification")

    duplicate_id: int | None = None
    if submission.sha256:
        dup_query = select(Notice.id).where(
            Notice.kind == "submission",
            Notice.sha256 == submission.sha256,
            Notice.id < submission.id,
        )
        if submission.institution_id is not None:
            dup_query = dup_query.where(Notice.institution_id == submission.institution_id)
        if submission.submitted_by is not None:
            dup_query = dup_query.where(Notice.submitted_by == submission.submitted_by)
        duplicate_id = db.scalar(dup_query.order_by(Notice.id.desc()).limit(1))

    listing_only_candidate = candidate is not None and _has_listing_only_evidence(candidate)
    suspicious: list[str] = []
    if not listing_only_candidate:
        if label in {"contradictory", "superseded", "corrected", "extended", "cancelled"}:
            if rationale:
                suspicious.append(rationale)
        if label != "consistent":
            for item in evidence or ():
                if item not in suspicious and any(
                    cue in item.lower()
                    for cue in (
                        "conflict",
                        "date safety check",
                        "contradict",
                        "supersed",
                        "cancel",
                        "altered",
                        "claim check:",
                        "reference number mismatch",
                        "shortened or messaging-group",
                        "upi or personal wallet",
                    )
                ):
                    suspicious.append(item)

    text = submission.redacted_text or ""
    for cue in _detect_suspicious_manipulation_cues(text):
        if cue not in suspicious:
            suspicious.append(cue)

    sub_ref = _notice_reference_no(submission)
    cand_ref = _notice_reference_no(candidate)
    ref_mismatch = bool(
        sub_ref and cand_ref and _normalize_ref_token(sub_ref) != _normalize_ref_token(cand_ref)
    )
    if ref_mismatch:
        msg = f"Reference number mismatch: submitted copy cites '{sub_ref}', official record cites '{cand_ref}'."
        if msg not in suspicious:
            suspicious.append(msg)

    missing: list[str] = []
    if candidate is None or student_verdict == "NOT_FOUND":
        missing.append("No matching official institutional notice was found in the current registry.")
    elif listing_only_candidate:
        missing.append("Official portal listing lacks extractable document text for full physical verification.")

    has_sig_or_seal = bool(_SIGNATURE_OR_SEAL_RE.search(text))
    if has_sig_or_seal and (student_verdict != "CONFIRMED" or suspicious):
        sig_note = (
            "Submitted copy contains signature, stamp, or authority wording; "
            "this never confirms authenticity without a matching authoritative record."
        )
        if suspicious or student_verdict == "CONTRADICTED":
            if sig_note not in suspicious:
                suspicious.append(sig_note)
        elif sig_note not in missing:
            missing.append(sig_note)

    if not _likely_typed_claim(submission):
        if not submission.issuer and not re.search(
            r"\b(?:university|institute|dean|registrar|office\s+of|principal|controller\s+of\s+examinations)\b",
            text,
            re.IGNORECASE,
        ):
            missing.append("No explicit issuing university or administrative office header detected.")
        if not sub_ref and not re.search(
            r"\b(?:ref(?:erence)?\s*(?:no|number)?|circular\s*(?:no|code)?)\b",
            text,
            re.IGNORECASE,
        ):
            missing.append("No reference or circular number detected in the submitted notice.")
        if not submission.notice_date and not _dates_in_text(text):
            missing.append("No printed date or schedule date detected in the submitted copy.")
    elif student_verdict == "PARTIALLY_SUPPORTED":
        missing.append("Notice does not explicitly specify all scope restrictions in your claim.")

    authoritative_candidate = bool(
        candidate is not None
        and not _has_listing_only_evidence(candidate)
        and (
            (candidate.source_url or "").startswith("https://")
            or candidate.extraction_quality in ("extracted", "issuer_submitted")
        )
    )
    has_specific_conflict = any(
        "mismatch" in item.lower() or "conflict" in item.lower() or "date safety check" in item.lower()
        for item in suspicious
    )
    if student_verdict == "CONTRADICTED" or (suspicious and has_specific_conflict and student_verdict != "NOT_FOUND"):
        authenticity_tier = "Suspicious"
        verification_status = "Suspicious / Conflicts Detected"
    elif suspicious:
        authenticity_tier = "Suspicious"
        verification_status = "Requires Manual Verification (Suspicious Cues)"
    elif student_verdict == "CONFIRMED" and authoritative_candidate:
        authenticity_tier = "Verified against an authoritative source"
    elif student_verdict == "CONFIRMED":
        authenticity_tier = "Likely genuine but not independently confirmed"
    else:
        authenticity_tier = "Unverified"

    return verification_status, authenticity_tier, suspicious, missing, duplicate_id


def student_verdict_for(
    submission: Notice,
    candidate: Notice | None,
    label: str,
    rationale: str | None = None,
) -> str:
    """Map internal notice relationships to cautious student-facing outcomes."""
    if candidate is None:
        return "NOT_FOUND"
    if _has_listing_only_evidence(candidate):
        return "NEEDS_MANUAL_VERIFICATION"
    if _likely_typed_claim(submission):
        if not (rationale or "").startswith("The official notice lists "):
            return "NEEDS_MANUAL_VERIFICATION"
        if label == "consistent" and "does not specify" in (rationale or "").casefold():
            return "PARTIALLY_SUPPORTED"
    if label == "consistent":
        return "CONFIRMED"
    if label == "contradictory":
        return "CONTRADICTED"
    if label in {"superseded", "corrected", "extended", "cancelled"}:
        return "CONTRADICTED"
    return "NEEDS_MANUAL_VERIFICATION"


def classify_submission(
    db: Session,
    submission: Notice,
    model: ComparisonModel | None = None,
    threshold: float | None = None,
) -> ComparisonOutcome:
    """Classify a submission against its best candidate and persist the edge.

    Applies confidence gating (GC-4): when confidence is below the threshold the
    label is forced to 'unresolved' and a review_case is created. The relation
    edge is always persisted with label, confidence, rationale, model and status.
    """
    settings = get_settings()
    model = model or get_comparison_model()
    threshold = settings.confidence_threshold if threshold is None else threshold

    evidence: list[str] = []
    student_summary: str | None = None
    student_verdict = "NEEDS_MANUAL_VERIFICATION"
    model_requested = getattr(model, "family", model.name)
    outcome_model_name = model.name
    semantic_ranking_succeeded: bool | None = True if model_requested == "semantic" else None
    semantic_classification_succeeded: bool | None = None
    used_exact_match_shortcut = False
    model_fallback_used = False
    try:
        candidates = retrieve_candidates(db, submission, model=model)
    except Exception as exc:  # model unavailable: preserve API flow as unresolved
        from finalsay.models_iface.semantic_model import SemanticModelUnavailable

        if not isinstance(exc, SemanticModelUnavailable):
            raise
        candidates = []
        semantic_ranking_succeeded = False
        model_fallback_used = True
        evidence.append(str(exc))
    best = candidates[0].notice if candidates else None
    best_score = candidates[0].score if candidates else None
    if candidates and candidates[0].lexical_fallback:
        semantic_ranking_succeeded = False
        model_fallback_used = True
    retrieval_mode = (
        "none" if not candidates
        else "exact" if candidates[0].exact_match
        else "semantic+tfidf" if candidates[0].semantic_similarity is not None
        else "tfidf_fallback" if candidates[0].lexical_fallback
        else "tfidf"
    )
    if candidates and candidates[0].semantic_similarity is not None:
        evidence.append(
            "Candidate retrieval: combined embedding/lexical rank "
            f"{candidates[0].score:.3f}; embedding cosine "
            f"{candidates[0].semantic_similarity:.3f}."
        )
    elif candidates:
        evidence.append(
            "Candidate retrieval: lexical/title fallback; semantic model ranking was unavailable."
        )
    if best is not None:
        digest = (best.sha256 or "")[:12]
        evidence.append(
            f"Candidate snapshot: Notice #{best.id} v{best.version_no}"
            + (f" (sha256={digest})" if digest else "")
            + "."
        )

    if best is None:
        # No sufficiently relevant official notice -> route to reviewer.
        label, confidence, rationale = (
            "unresolved",
            0.0,
            "No sufficiently relevant official notice was available for comparison.",
        )
        if evidence:
            rationale = f"Semantic comparison unavailable: {evidence[0]}"
        gated = True
        student_verdict = "NOT_FOUND"
    else:
        premise = _submission_text(best)
        hypothesis = _submission_text(submission)
        is_verbatim_match = False
        claim_label, claim_summary = _claim_schedule_check(submission, best)
        if claim_label and claim_summary:
            # For concise typed claims, compare the claimed activity/date with
            # the matching category's schedule row. Whole-notice NLI often
            # attends to publication or unrelated schedule dates instead.
            label, confidence, rationale = claim_label, 0.0, claim_summary
            outcome_model_name = "claim-schedule-evidence"
            student_summary = claim_summary
            gender_unconfirmed = "does not specify a girls-only rule" in claim_summary.casefold()
            student_verdict = (
                "CONTRADICTED" if claim_label == "contradictory"
                else "PARTIALLY_SUPPORTED" if gender_unconfirmed
                else "CONFIRMED"
            )
            evidence.append(f"Claim check: {claim_summary}")
            category, dates = _category_deadline_evidence(best, submission.redacted_text or "")
            if category and dates:
                from finalsay.models_iface.semantic_model import _MONTHS
                rendered = ", ".join(
                    f"{day} {next((name.title() for name, number in _MONTHS.items() if number == month and len(name) > 3), str(month))}{f' {year}' if year else ''}"
                    for month, day, year in sorted(dates, key=lambda d: (d[2] or 0, d[0], d[1]))
                )
                evidence.append(f"Schedule evidence for {category}: {rendered}.")
            evidence.append(
                f"Publication date: {best.published_date or 'not available'}; it was not compared as a deadline."
            )
            gated = False
        elif _likely_typed_claim(submission):
            label, confidence = "unresolved", 0.0
            outcome_model_name = "claim-manual-review"
            rationale = (
                "A related official notice was found, but FinalSay could not verify the "
                "specific claim from a clearly applicable passage in the readable source. "
                "No conclusion was made about whether your information is correct."
            )
            student_summary = rationale
            claim_summary = rationale
            student_verdict = "NEEDS_MANUAL_VERIFICATION"
            evidence.append("Claim check: no sufficiently specific official evidence was identified for this claim.")
            gated = True
        else:
            from finalsay.services.fact_diff import compare_structured_facts, strip_scraper_wrappers

            sub_raw = submission.redacted_text or ""
            best_raw = best.redacted_text or ""
            best_source_text = best_raw
            supplemental = getattr(best, "supplemental_extracted_text", "") or ""
            if supplemental and len(strip_scraper_wrappers(best_source_text)) < len(supplemental):
                best_source_text = supplemental
            best_body_raw = strip_scraper_wrappers(best_source_text)
            sub_norm = re.sub(r"\s+", " ", sub_raw).strip()
            best_raw_full_norm = re.sub(r"\s+", " ", best_raw).strip()
            best_supp_norm = re.sub(r"\s+", " ", supplemental).strip()
            best_norm = re.sub(r"\s+", " ", best_body_raw).strip()
            has_contradict_words = bool(re.search(r"\b(cancel|postpon|reschedul|delay|extend|fake|rumou?r)", sub_norm.lower()))
            is_verbatim_match = bool(
                sub_norm
                and (
                    (best_raw_full_norm and sub_norm == best_raw_full_norm)
                    or (best_supp_norm and sub_norm == best_supp_norm)
                    or (
                        best_norm
                        and sub_norm == best_norm
                        and not compare_structured_facts(
                            best_source_text,
                            sub_raw,
                            official_title=best.title,
                            official_issuer=best.issuer,
                            submitted_issuer=submission.issuer,
                        )
                    )
                )
            )

            if is_verbatim_match:
                used_exact_match_shortcut = True
                outcome_model_name = "exact-match"
                label, confidence, rationale = (
                    "consistent",
                    0.99,
                    "The submitted notice matches the readable official notice.",
                )
                gated = False
                student_verdict = "CONFIRMED"
                student_summary = "The physical text in your copy matches the readable official notice."
                evidence.append("Physical match: submitted notice is identical to the official notice.")
                if has_contradict_words:
                    evidence.append(
                        "Note: the official notice itself announces a cancellation, postponement, or schedule change; verify the latest version on the institutional portal."
                    )
            else:
                detailed = getattr(model, "classify_with_evidence", None)
                try:
                    if detailed is not None:
                        label, confidence, rationale, model_evidence = detailed(premise, hypothesis)
                        evidence.extend(model_evidence)
                        if model_requested == "semantic":
                            semantic_classification_succeeded = True
                    else:
                        label, confidence, rationale = model.classify(premise, hypothesis)
                        evidence.append(rationale)
                except Exception as exc:  # model weights unavailable: return reviewable result, not 500
                    from finalsay.models_iface.semantic_model import SemanticModelUnavailable

                    if not isinstance(exc, SemanticModelUnavailable):
                        raise
                    outcome_model_name = "semantic-unavailable"
                    semantic_classification_succeeded = False
                    model_fallback_used = True
                    label, confidence, rationale = (
                        "unresolved",
                        0.0,
                        "A likely official notice was found, but the local comparison model "
                        "could not be loaded. Routed to reviewer without asserting a label.",
                    )
                    evidence.append(str(exc))

        detected_differences: list[dict[str, str]] = []
        if not claim_summary:
            # Confidence gating (GC-4): never force a guess below the threshold.
            gated = confidence < threshold or label == "unresolved"
            if label == "unresolved":
                rationale = (
                    f"{rationale} The model did not support a resolved relationship; "
                    "routed to reviewer."
                )
                label = "unresolved"
            elif confidence < threshold:
                rationale = (
                    f"{rationale} Confidence {confidence:.2f} is below the "
                    f"threshold {threshold:.2f}; routed to reviewer."
                )
                label = "unresolved"

            schedule_conflicts = _schedule_date_conflicts(best, submission) if not is_verbatim_match and label == "consistent" else {}
            if not is_verbatim_match and label == "consistent" and schedule_conflicts:
                for category, (official_dates, submitted_dates) in sorted(schedule_conflicts.items()):
                    evidence.append(
                        f"Date safety check ({category}): official notice contains "
                        f"{sorted(official_dates, key=lambda d: (d[2] or 0, d[0], d[1]))}; submitted notice contains "
                        f"{sorted(submitted_dates, key=lambda d: (d[2] or 0, d[0], d[1]))}."
                    )
                if _official_revision_explains_conflict(best, submission, schedule_conflicts):
                    label = "superseded"
                    rationale = (
                        "The current official notice explicitly revises a schedule "
                        "date in the submitted copy. The submitted notice is superseded."
                    )
                    student_verdict = student_verdict_for(submission, best, label, rationale)
                else:
                    rationale = (
                        "The model found the notices semantically similar, but their "
                        "schedule or deadline dates conflict. Routed to reviewer instead "
                        "of asserting that both notices are consistent."
                    )
                    label = "unresolved"
                    gated = True
                    student_verdict = "NEEDS_MANUAL_VERIFICATION"

            if not is_verbatim_match and not _has_listing_only_evidence(best):
                best_source_text = best.redacted_text or ""
                supplemental = getattr(best, "supplemental_extracted_text", "") or ""
                if supplemental and len(best_source_text) < len(supplemental):
                    best_source_text = supplemental
                structured_diffs = compare_structured_facts(
                    best_source_text,
                    submission.redacted_text or "",
                    official_title=best.title,
                    official_issuer=best.issuer,
                    submitted_issuer=submission.issuer,
                )
                detected_differences = [diff.as_dict() for diff in structured_diffs]
                for diff in structured_diffs:
                    if diff.summary not in evidence:
                        evidence.append(diff.summary)
                if structured_diffs and label == "consistent":
                    non_conflict_cats = {"omitted_requirement", "added_clause", "incomplete_excerpt"}
                    has_direct_conflict = any(
                        diff.category not in non_conflict_cats for diff in structured_diffs
                    )
                    if has_direct_conflict:
                        label = "contradictory"
                        confidence = max(confidence, 0.86)
                        rationale = structured_diffs[0].summary
                        student_verdict = "CONTRADICTED"
                        gated = False
                    else:
                        label = "unresolved"
                        confidence = min(confidence, 0.65)
                        rationale = (
                            f"{structured_diffs[0].summary} "
                            "Routed to manual verification instead of confirming or declaring fraud without a direct contradiction."
                        )
                        student_verdict = "NEEDS_MANUAL_VERIFICATION"
                        gated = True

        if best is not None:
            sub_ref = _notice_reference_no(submission)
            cand_ref = _notice_reference_no(best)
            if (
                sub_ref
                and cand_ref
                and _normalize_ref_token(sub_ref) != _normalize_ref_token(cand_ref)
            ):
                ref_msg = f"Reference number mismatch: submitted copy cites '{sub_ref}', official record cites '{cand_ref}'."
                if ref_msg not in evidence:
                    evidence.append(ref_msg)
                if not claim_summary and label == "consistent":
                    label = "contradictory"
                    confidence = max(confidence, 0.88)
                    rationale = ref_msg
                    student_verdict = "CONTRADICTED"
                    gated = False
            elif (
                sub_ref
                and not cand_ref
                and not _has_listing_only_evidence(best)
                and (submission.redacted_text or "").strip() != (best.redacted_text or "").strip()
            ):
                ref_note = (
                    f"Reference number check: submitted copy cites '{sub_ref}', "
                    "which does not appear in the matched official notice."
                )
                if ref_note not in evidence:
                    evidence.append(ref_note)

        manipulation_cues = _detect_suspicious_manipulation_cues(
            submission.redacted_text or ""
        )
        # Only flag manipulation cues that were NOT already present verbatim in the official record.
        official_cues = set(_detect_suspicious_manipulation_cues(best.redacted_text or "")) if best is not None else set()
        new_manipulation_cues = [cue for cue in manipulation_cues if cue not in official_cues]
        if new_manipulation_cues:
            for cue in new_manipulation_cues:
                if cue not in evidence:
                    evidence.append(cue)
            if not claim_summary and label == "consistent":
                label = "contradictory"
                confidence = max(confidence, 0.82)
                rationale = new_manipulation_cues[0]
                student_verdict = "CONTRADICTED"
                gated = False

        if _has_listing_only_evidence(best):
            evidence.append(
                "The likely official match is available only as a portal listing; its source document text was not retrieved."
            )
            student_verdict = "NEEDS_MANUAL_VERIFICATION"
            student_summary = (
                "A related official portal listing was found, but FinalSay could not read "
                "the original document. Its dates and instructions need manual checking. "
                "This is not a finding that your notice is false."
            )
            if label != "unresolved":
                rationale = (
                    "The closest same-topic official notice is only a portal listing, so "
                    "the relationship cannot be verified from the original document. "
                    "Routed to reviewer instead of applying the model's provisional label."
                )
                label = "unresolved"
            else:
                rationale = (
                    f"{rationale} The matching official record is only a portal listing, "
                    "so the source document could not be checked."
                )
            gated = True

        if student_verdict == "NEEDS_MANUAL_VERIFICATION":
            if (
                best_score is not None
                and best_score == 0.0
                and candidates
                and candidates[0].semantic_similarity is None
                and label == "unresolved"
                and not _likely_typed_claim(submission)
                and "threshold" not in rationale.lower()
            ):
                student_verdict = "NOT_FOUND"
                student_summary = "No notice in your selected college shared matching subject content with your submission."
            else:
                student_verdict = student_verdict_for(submission, best, label, rationale)

    prior_open_cases = db.scalars(
        select(ReviewCase)
        .join(RelationEdge, RelationEdge.id == ReviewCase.edge_id)
        .where(
            RelationEdge.src_notice_id == submission.id,
            ReviewCase.status == "open",
        )
    ).all()
    for old_case in prior_open_cases:
        old_case.status = "superseded"

    status = "unresolved" if label == "unresolved" else "auto"
    edge = RelationEdge(
        src_notice_id=submission.id,
        dst_notice_id=best.id if best is not None else submission.id,
        label=label,
        confidence=confidence,
        rationale=rationale,
        model=outcome_model_name,
        status=status,
    )
    db.add(edge)
    db.flush()

    review_case: ReviewCase | None = None
    if label == "unresolved":
        review_case = ReviewCase(
            edge_id=edge.id,
            status="open",
            assigned_role="reviewer",
        )
        db.add(review_case)
        db.flush()

    verification_status, authenticity_tier, suspicious_signals, missing_elements, duplicate_submission_id = (
        verification_audit_for(
            db,
            submission,
            best,
            label,
            rationale,
            student_verdict,
            evidence=evidence,
        )
    )
    if duplicate_submission_id is not None:
        dup_note = f"Duplicate notice check: content hash matches earlier submission #{duplicate_submission_id}."
        if dup_note not in evidence:
            evidence.append(dup_note)

    snapshot_text = ""
    if best is not None:
        from finalsay.services.fact_diff import strip_scraper_wrappers

        cand_redacted = (best.redacted_text or "").strip()
        supp_redacted = (getattr(best, "supplemental_extracted_text", "") or "").strip()
        snapshot_text = supp_redacted if (supp_redacted and len(strip_scraper_wrappers(cand_redacted)) < len(supp_redacted)) else cand_redacted

    edge.evidence_json = json.dumps(evidence)
    edge.candidate_score = best_score
    edge.student_verdict = student_verdict
    edge.student_summary = student_summary
    edge.candidate_sha256 = best.sha256 if best is not None else None
    edge.extraction_sha256 = extraction_snapshot_sha256(best)
    edge.detected_differences_json = json.dumps(locals().get("detected_differences", []))
    edge.candidate_text_snapshot = snapshot_text[:40_000] if snapshot_text else None
    db.flush()

    limitations: list[str] = []
    if best is None:
        limitations.append("No matching official notice was found in the synced institutional corpus.")
    elif _has_listing_only_evidence(best):
        limitations.append("The matched official record is a portal listing without retrieved full-document text.")
    if snapshot_text and len(snapshot_text) > 40_000:
        limitations.append("The stored snapshot is limited to the first 40,000 characters.")
    if used_exact_match_shortcut:
        limitations.append("The text matched directly. No NLI classification was performed.")
    elif outcome_model_name == "mock":
        limitations.append("Evaluated with the deterministic rule-based engine rather than the semantic NLI model.")
    else:
        limitations.append("Similarity and NLI scores are model ranking evidence, not calibrated authenticity probabilities.")
    if gated:
        limitations.append("Confidence or evidence ambiguity triggered manual reviewer gating.")

    return ComparisonOutcome(
        edge=edge,
        candidate=best,
        label=label,
        confidence=confidence,
        rationale=rationale,
        gated=gated,
        review_case=review_case,
        evidence=evidence,
        candidate_score=best_score,
        student_summary=student_summary,
        student_verdict=student_verdict,
        verification_status=verification_status,
        authenticity_tier=authenticity_tier,
        suspicious_signals=suspicious_signals,
        missing_elements=missing_elements,
        duplicate_submission_id=duplicate_submission_id,
        detected_differences=locals().get("detected_differences", []),
        model_version=outcome_model_name,
        model_requested=model_requested,
        model_used=outcome_model_name,
        retrieval_mode=retrieval_mode,
        semantic_ranking_succeeded=semantic_ranking_succeeded,
        semantic_classification_succeeded=semantic_classification_succeeded,
        used_exact_match_shortcut=used_exact_match_shortcut,
        model_fallback_used=model_fallback_used,
        limitations=limitations,
    )
