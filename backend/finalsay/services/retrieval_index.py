"""Cached per-institution exact-match and TF-IDF (1-2 gram) retrieval index."""

from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import dataclass
import hashlib
import math
import re
import threading
import unicodedata
from typing import Iterable

from finalsay.services.fact_diff import strip_scraper_wrappers

_TOKEN_RE = re.compile(r"[a-z0-9\u0900-\u097f\u0a00-\u0a7f\u0c80-\u0cff]+")
_CACHE_LOCK = threading.RLock()
_INDEX_CACHE: OrderedDict[tuple[int | None, str], "InstitutionRetrievalIndex"] = OrderedDict()
_MAX_CACHED_INSTITUTIONS = 32
_VERSION_BY_INST: dict[int | None, int] = {}


def normalize_for_exact_match(text: str | None) -> str:
    """Normalize whitespace, case, and Unicode NFKC for exact notice matching."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().casefold()


def _word_ngrams(text: str | None) -> list[str]:
    if not text:
        return []
    words = [t for t in _TOKEN_RE.findall(unicodedata.normalize("NFKC", text).casefold()) if len(t) >= 2]
    if not words:
        return []
    grams = list(words)
    for i in range(len(words) - 1):
        grams.append(f"{words[i]} {words[i + 1]}")
    return grams


@dataclass
class InstitutionRetrievalIndex:
    """In-memory exact-match lookup + L2-normalized TF-IDF index for one institution."""

    exact_map: dict[str, int]
    idf: dict[str, float]
    doc_vectors: dict[int, dict[str, float]]

    @classmethod
    def build(cls, docs: Iterable[tuple[int, str, str, list[str]]]) -> "InstitutionRetrievalIndex":
        """Build from iterable of ``(notice_id, title, body_text, extra_texts)``."""
        exact_map: dict[str, int] = {}
        tf_by_doc: dict[int, Counter[str]] = {}
        df: Counter[str] = Counter()
        doc_count = 0

        for notice_id, title, body_text, extra_texts in docs:
            doc_count += 1
            for candidate_text in (body_text, strip_scraper_wrappers(body_text), *extra_texts):
                norm = normalize_for_exact_match(candidate_text)
                if norm and norm not in exact_map:
                    exact_map[norm] = notice_id

            combined = "\n".join(part for part in (title, title, body_text, *extra_texts) if part)
            counts = Counter(_word_ngrams(combined))
            tf_by_doc[notice_id] = counts
            for term in counts:
                df[term] += 1

        idf: dict[str, float] = {
            term: math.log((1.0 + doc_count) / (1.0 + freq)) + 1.0
            for term, freq in df.items()
        }
        doc_vectors: dict[int, dict[str, float]] = {}
        for notice_id, counts in tf_by_doc.items():
            vec: dict[str, float] = {}
            sq_sum = 0.0
            for term, tf in counts.items():
                weight = (1.0 + math.log(tf)) * idf[term]
                vec[term] = weight
                sq_sum += weight * weight
            if sq_sum > 0.0:
                inv_norm = 1.0 / math.sqrt(sq_sum)
                for term in vec:
                    vec[term] *= inv_norm
            doc_vectors[notice_id] = vec

        return cls(exact_map=exact_map, idf=idf, doc_vectors=doc_vectors)

    def query(self, text: str, title: str | None = None) -> tuple[int | None, dict[int, float]]:
        """Return ``(exact_match_notice_id, tfidf_cosine_scores)``."""
        norm = normalize_for_exact_match(text)
        exact_id = self.exact_map.get(norm)
        if exact_id is None and title and norm:
            # Also allow exact match when submission lacks wrapper headers or includes title prefix
            norm_no_wrap = normalize_for_exact_match(strip_scraper_wrappers(text))
            exact_id = self.exact_map.get(norm_no_wrap)

        q_text = f"{title or ''}\n{text or ''}".strip()
        q_counts = Counter(_word_ngrams(q_text))
        q_vec: dict[str, float] = {}
        sq_sum = 0.0
        for term, tf in q_counts.items():
            term_idf = self.idf.get(term)
            if term_idf is None:
                continue
            weight = (1.0 + math.log(tf)) * term_idf
            q_vec[term] = weight
            sq_sum += weight * weight

        if sq_sum <= 0.0:
            return exact_id, {}

        inv_norm = 1.0 / math.sqrt(sq_sum)
        for term in q_vec:
            q_vec[term] *= inv_norm

        scores: dict[int, float] = {}
        for notice_id, doc_vec in self.doc_vectors.items():
            dot = 0.0
            for term, q_w in q_vec.items():
                d_w = doc_vec.get(term)
                if d_w is not None:
                    dot += q_w * d_w
            if dot > 0.0:
                scores[notice_id] = min(1.0, dot)
        return exact_id, scores


def invalidate_institution_index(institution_id: int | None = None) -> None:
    """Invalidate cached TF-IDF index for an institution (or all if None)."""
    with _CACHE_LOCK:
        if institution_id is None:
            _INDEX_CACHE.clear()
            _VERSION_BY_INST.clear()
        else:
            _VERSION_BY_INST[institution_id] = _VERSION_BY_INST.get(institution_id, 0) + 1
            for key in [k for k in _INDEX_CACHE if k[0] == institution_id]:
                _INDEX_CACHE.pop(key, None)


def get_institution_index(
    institution_id: int | None,
    officials: list,
    supplements_by_id: dict[int, list[str]],
) -> InstitutionRetrievalIndex:
    """Return a cached retrieval index matching the exact current official corpus signature."""
    with _CACHE_LOCK:
        ver = _VERSION_BY_INST.get(institution_id, 0)
        sig_parts = []
        for n in sorted(officials, key=lambda item: item.id):
            supp_texts = supplements_by_id.get(n.id, ())
            supp_hash = (
                hashlib.sha256("\n".join(supp_texts).encode("utf-8")).hexdigest()[:16]
                if supp_texts
                else "0"
            )
            meta_hash = hashlib.sha256(
                "\x1f".join(
                    [
                        n.title or "",
                        n.issuer or "",
                        str(n.published_date or ""),
                        str(n.version_no or 1),
                        "1" if getattr(n, "is_current", True) else "0",
                        getattr(n, "admin_status", "") or "",
                        getattr(n, "source_state", "") or "",
                    ]
                ).encode("utf-8")
            ).hexdigest()[:16]
            sig_parts.append(f"{n.id}:{n.sha256 or ''}:{supp_hash}:{meta_hash}")
        sig = hashlib.sha256(f"v{ver}|{'|'.join(sig_parts)}".encode("utf-8")).hexdigest()[:24]
        cache_key = (institution_id, sig)
        cached = _INDEX_CACHE.get(cache_key)
        if cached is not None:
            _INDEX_CACHE.move_to_end(cache_key)
            return cached

    built = InstitutionRetrievalIndex.build(
        (
            n.id,
            n.title or "",
            n.redacted_text or "",
            supplements_by_id.get(n.id, []),
        )
        for n in officials
    )
    with _CACHE_LOCK:
        _INDEX_CACHE[cache_key] = built
        _INDEX_CACHE.move_to_end(cache_key)
        while len(_INDEX_CACHE) > _MAX_CACHED_INSTITUTIONS:
            _INDEX_CACHE.popitem(last=False)
    return built
