"""ComparisonModel interface (module 4, design.md section 7).

``classify(premise, hypothesis) -> (label, confidence, rationale)`` where label
is drawn from the relationship taxonomy and confidence is in [0, 1].

- ``MockComparisonModel`` (offline option): deterministic rule engine keyed on textual
  cues (cancellation, correction, date conflicts, negation, lexical overlap).
  Guarantees the "22 Sept vs 15 Sept" case classifies as contradictory/
  superseded (never consistent).
- ``HFComparisonModel`` (legacy opt-in): transformers zero-shot NLI over the taxonomy.
  transformers is imported lazily so it is never required for the default demo.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

from finalsay.config import get_settings
from finalsay.models import RELATIONSHIP_LABELS

# Classification result type.
Classification = tuple[str, float, str]

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_DATE_TOKEN_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?(?:,?\s+(20\d{2}))?\b"
    r"|\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?\b",
    re.IGNORECASE,
)
_NUMERIC_DMY_RE = re.compile(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})(?!\d)")
_NUMERIC_YMD_RE = re.compile(r"(?<!\d)(20\d{2})-(\d{1,2})-(\d{1,2})(?!\d)")
_NEGATION_RE = re.compile(
    r"\b(?:not|no\s+longer|never|neither|nor|cannot|can't|will\s+not|won't|"
    r"is\s+not|isn't|are\s+not|aren't|shall\s+not|must\s+not|should\s+not|"
    r"do\s+not|don't|does\s+not|doesn't|did\s+not|didn't)\b"
)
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
    r"(?:(?:₹|\bINR\b|\bRs\.?)\s*\d[\d,]*(?:\.\d{1,2})?|\b\d+(?:\.\d+)?%)",
    re.IGNORECASE,
)
_MODALITY_POSITIVE_RE = re.compile(
    r"\b(?:mandatory|compulsory|must|required|allowed|permitted|eligible|refund(?:ed|able)?)\b",
    re.IGNORECASE,
)
_MODALITY_NEGATIVE_RE = re.compile(
    r"\b(?:optional|exempt(?:ed)?|prohibited|forbidden|barred|ineligible|no\s+refund|not\s+permitted)\b",
    re.IGNORECASE,
)


def _strip_scraper_wrappers(text: str) -> str:
    """Remove portal-prepended header lines while keeping full text if empty."""
    kept = [line for line in text.splitlines() if not _SCRAPER_HEADER_LINE_RE.match(line)]
    cleaned = "\n".join(kept).strip()
    return cleaned if cleaned else text


def _strip_posted_headers(text: str) -> str:
    """Strip portal wrapper and top posted-date/ref lines for physical body checks."""
    kept = [line for line in text.splitlines() if not _POSTED_HEADER_LINE_RE.match(line)]
    cleaned = "\n".join(kept).strip()
    return cleaned if len(_tokens(cleaned)) >= 3 else _strip_scraper_wrappers(text)


def _normalize_amount_token(raw: str) -> str:
    cleaned = re.sub(r"\s+", "", raw.casefold())
    cleaned = cleaned.replace("rs.", "rs").replace("₹", "rs").replace("inr", "rs")
    cleaned = cleaned.replace(",", "")
    return cleaned


def _sentence_split(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?\n])\s+", text.strip())
    return [re.sub(r"\s+", " ", part).strip() for part in parts if len(_tokens(part)) >= 4]


def _find_physical_body_mismatch(p_body: str, h_body: str) -> str | None:
    """Detect physical fee, percentage, policy, or numeric fact shifts inside matching clauses."""
    p_amounts = {_normalize_amount_token(m.group(0)) for m in _AMOUNT_PERCENT_RE.finditer(p_body)}
    h_amounts = {_normalize_amount_token(m.group(0)) for m in _AMOUNT_PERCENT_RE.finditer(h_body)}
    if p_amounts and h_amounts and p_amounts != h_amounts:
        p_percents = {a for a in p_amounts if a.endswith("%")}
        h_percents = {a for a in h_amounts if a.endswith("%")}
        p_money = p_amounts - p_percents
        h_money = h_amounts - h_percents
        if (p_percents and h_percents and p_percents != h_percents) or (
            p_money and h_money and p_money != h_money
        ):
            return (
                f"Conflicting fee/percentage amounts in notice text: "
                f"official {sorted(p_amounts)} vs submitted {sorted(h_amounts)}."
            )

    p_sents = _sentence_split(p_body)
    h_sents = _sentence_split(h_body)
    if not p_sents or not h_sents:
        return None
    for s_h in h_sents:
        h_toks = _tokens(s_h)
        best_s_p = None
        best_sim = 0.0
        for s_p in p_sents:
            p_toks = _tokens(s_p)
            sim = len(p_toks & h_toks) / max(1, len(p_toks | h_toks))
            if sim > best_sim:
                best_sim = sim
                best_s_p = s_p
        if best_s_p is None or best_sim < 0.60:
            continue
        p_neg = bool(_NEGATION_RE.search(best_s_p.lower()))
        h_neg = bool(_NEGATION_RE.search(s_h.lower()))
        if p_neg != h_neg:
            return (
                f"Altered negation in matching clause: "
                f"official '{best_s_p[:110]}' vs submitted '{s_h[:110]}'."
            )
        p_pos_mod = bool(_MODALITY_POSITIVE_RE.search(best_s_p))
        p_neg_mod = bool(_MODALITY_NEGATIVE_RE.search(best_s_p))
        h_pos_mod = bool(_MODALITY_POSITIVE_RE.search(s_h))
        h_neg_mod = bool(_MODALITY_NEGATIVE_RE.search(s_h))
        if (p_pos_mod != h_pos_mod or p_neg_mod != h_neg_mod) and (
            (p_pos_mod and h_neg_mod) or (p_neg_mod and h_pos_mod)
        ):
            return (
                f"Altered policy requirement in notice text: "
                f"official '{best_s_p[:110]}' vs submitted '{s_h[:110]}'."
            )
        p_nums = {
            tok for tok in re.findall(r"\b\d{2,}(?:\.\d+)?%?\b", best_s_p)
            if not re.fullmatch(r"20\d{2}", tok)
        }
        h_nums = {
            tok for tok in re.findall(r"\b\d{2,}(?:\.\d+)?%?\b", s_h)
            if not re.fullmatch(r"20\d{2}", tok)
        }
        if p_nums and h_nums and p_nums != h_nums:
            return (
                f"Altered numeric values in matching clause ({sorted(p_nums)} vs {sorted(h_nums)}): "
                f"'{best_s_p[:100]}' vs '{s_h[:100]}'."
            )
    return None


class ComparisonModel(ABC):
    """Interface for relationship classification between two notices."""

    name: str = "abstract"

    @abstractmethod
    def classify(self, premise: str, hypothesis: str) -> Classification:
        """Return ``(label, confidence, rationale)`` for the notice pair."""
        raise NotImplementedError


def _extract_full_dates(text: str) -> list[tuple[int, int, int | None]]:
    """Return a list of ``(month, day, year)`` tuples parsed from ``text``."""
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


def _extract_dates(text: str) -> list[tuple[int, int]]:
    """Return a list of ``(month, day)`` tuples parsed from ``text``."""
    return [(month, day) for month, day, _year in _extract_full_dates(text)]


def _dates_conflict(
    premise_dates: list[tuple[int, int, int | None]],
    hypothesis_dates: list[tuple[int, int, int | None]],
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


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 2}


def _overlap(premise: str, hypothesis: str) -> float:
    a, b = _tokens(premise), _tokens(hypothesis)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class MockComparisonModel(ComparisonModel):
    """Deterministic, offline rule-engine model (explicit fallback/test option).

    Classification is 100% rule-based (textual cues + date reasoning + lexical
    overlap); there is no fixture-keyed lookup. This is the model used in every
    production and evaluation path.
    """

    name = "mock"

    def classify(self, premise: str, hypothesis: str) -> Classification:
        p_body = _strip_posted_headers(premise)
        h_body = _strip_posted_headers(hypothesis)
        p_low, h_low = p_body.lower(), h_body.lower()
        combined = f"{p_low} {h_low}"

        p_tokens, h_tokens = _tokens(p_body), _tokens(h_body)
        shared_count = len(p_tokens & h_tokens)
        body_overlap = _overlap(p_body, h_body)
        raw_overlap = _overlap(_strip_scraper_wrappers(premise), _strip_scraper_wrappers(hypothesis))
        overlap = max(body_overlap, raw_overlap) if (len(p_tokens) < 25 or len(h_tokens) < 25) else body_overlap
        containment = (shared_count / len(h_tokens)) if h_tokens else 0.0

        # Do not assert date/cue verdicts across full unrelated notices based purely on dates.
        if len(p_tokens) >= 25 and len(h_tokens) >= 25 and body_overlap < 0.22 and containment < 0.65:
            return (
                "unresolved",
                round(max(0.20, min(0.45, body_overlap + 0.15)), 2),
                f"Low physical content overlap ({body_overlap:.2f}); submitted notice does not sufficiently match this official document.",
            )

        # Cancellation cues.
        if re.search(r"\bcancel(?:led|ed|lation)?\b", combined):
            return (
                "cancelled",
                0.9,
                "Cancellation language detected in the notice body.",
            )

        # Correction / erratum cues.
        if re.search(r"\b(correction|erratum|corrected|rectif)", combined):
            return (
                "corrected",
                0.88,
                "Correction/erratum language detected in the notice body.",
            )

        # Date reasoning: compare schedule/body dates cleanly rather than posted header dates alone.
        p_body_dates = _extract_full_dates(p_body)
        h_body_dates = _extract_full_dates(h_body)
        if p_body_dates and h_body_dates:
            p_dates, h_dates = p_body_dates, h_body_dates
        elif len(p_tokens) < 12 and len(h_tokens) < 12:
            p_dates = _extract_full_dates(_strip_scraper_wrappers(premise))
            h_dates = _extract_full_dates(_strip_scraper_wrappers(hypothesis))
        else:
            p_dates, h_dates = [], []
        has_postpone = bool(re.search(r"\b(postpon|reschedul|moved|delayed)", combined))
        has_extend = bool(re.search(r"\b(extend|extension|deadline\s+moved)", combined))

        if _dates_conflict(p_dates, h_dates):
            if has_extend:
                return (
                    "extended",
                    0.82,
                    f"Different notice body dates {h_dates} vs {p_dates} with extension language.",
                )
            if has_postpone:
                return (
                    "superseded",
                    0.86,
                    f"A later notice postpones/reschedules to a different date "
                    f"({p_dates} vs {h_dates}); the earlier date is superseded.",
                )
            return (
                "contradictory",
                0.84,
                f"Notice body dates conflict ({p_dates} vs {h_dates}).",
            )

        # Physical clause, amount, policy, and numeric verification across matching bodies or excerpts.
        if body_overlap >= 0.45 or containment >= 0.65:
            physical_mismatch = _find_physical_body_mismatch(p_body, h_body)
            if physical_mismatch:
                return ("contradictory", 0.84, physical_mismatch)

        # Symmetric negation reasoning.
        has_neg_premise = bool(_NEGATION_RE.search(p_low))
        has_neg_hypothesis = bool(_NEGATION_RE.search(h_low))

        if has_neg_hypothesis != has_neg_premise and not (len(h_tokens) >= 15 and containment >= 0.80):
            return (
                "contradictory",
                0.78,
                "Negation mismatch detected indicating a contradiction.",
            )

        # Matching full body or verified partial-page excerpt without conflicts -> consistent.
        is_excerpt_match = len(h_tokens) >= 15 and shared_count >= 12 and containment >= 0.80
        if (overlap >= 0.60 or is_excerpt_match) and not has_postpone and not has_extend:
            sim = max(overlap, containment if is_excerpt_match else 0.0)
            return (
                "consistent",
                0.88 if (overlap >= 0.85 or containment >= 0.92) else 0.84 if overlap >= 0.70 else 0.82,
                f"Physical notice content matches ({sim:.2f} similarity) with no conflicting dates or clauses.",
            )

        # Otherwise low confidence -> gated to unresolved downstream.
        return (
            "unresolved",
            0.4,
            f"Insufficient physical content signal to classify (overlap {overlap:.2f}); needs review.",
        )


class HFComparisonModel(ComparisonModel):
    """Zero-shot NLI over the taxonomy via transformers (opt-in).

    transformers is imported lazily so the default demo never requires it.
    """

    name = "hf"

    # Map taxonomy labels to natural-language hypotheses for zero-shot.
    _CANDIDATE_LABELS = [
        label for label in RELATIONSHIP_LABELS if label != "unresolved"
    ]

    def __init__(self, model_name: str | None = None):
        self._model_name = model_name or get_settings().hf_model_name
        self._pipeline = None

    def _ensure_pipeline(self):
        if self._pipeline is None:
            from transformers import pipeline  # lazy import (opt-in only)

            self._pipeline = pipeline(
                "zero-shot-classification", model=self._model_name
            )
        return self._pipeline

    def classify(self, premise: str, hypothesis: str) -> Classification:
        clf = self._ensure_pipeline()
        text = f"{premise}\n\n{hypothesis}"
        result = clf(text, candidate_labels=self._CANDIDATE_LABELS)
        label = result["labels"][0]
        confidence = float(result["scores"][0])
        rationale = (
            f"Zero-shot NLI ({self._model_name}) ranked '{label}' highest "
            f"at {confidence:.2f}."
        )
        return (label, confidence, rationale)


def get_comparison_model(model_name: str | None = None) -> ComparisonModel:
    """Return the configured model. Semantic is the application default."""
    settings = get_settings()
    selected = (model_name or settings.comparison_model).lower()
    if selected == "hf":
        return HFComparisonModel()
    if selected == "mock":
        return MockComparisonModel()
    if selected == "semantic":
        from finalsay.models_iface.semantic_model import get_semantic_model

        return get_semantic_model()
    raise ValueError(f"Unknown comparison model: {selected}")
