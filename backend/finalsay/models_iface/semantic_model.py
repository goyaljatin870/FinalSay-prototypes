"""Local semantic retrieval and NLI for institutional notice comparisons.

The embedding encoder retrieves likely notice topics; the NLI cross-encoder
then reads the official notice as premise and the forwarded notice as
hypothesis. Both models are lazy-loaded and run locally on CPU.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
import re
import hashlib
import math
import os
import tempfile
import threading
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from finalsay.config import get_settings
from finalsay.models_iface.comparison_model import ComparisonModel
from finalsay.services.fact_diff import compare_structured_facts, unicode_tokens as _tokens

if TYPE_CHECKING:
    from finalsay.models import Notice


class SemanticModelUnavailable(RuntimeError):
    """Raised when local model weights or dependencies cannot be loaded."""


_MODEL_LOCK = threading.RLock()
_EMBEDDING_CACHE_LOCK = threading.RLock()
_PAIR_CACHE_LOCK = threading.RLock()
_RUNTIME_CANARY: dict[str, object] = {
    "verified": False,
    "detail": "Bounded semantic inference verification has not completed yet.",
    "verified_at": None,
}
_MAX_EMBEDDING_CACHE = 16384
_MAX_PAIR_CACHE = 2048
_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3,
    "march": 3, "apr": 4, "april": 4, "may": 5, "jun": 6,
    "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH_PATTERN = "|".join(
    re.escape(month)
    for month in sorted(_MONTHS, key=len, reverse=True)
)
_SEMANTIC_RANK_WEIGHT = 0.8
_MAX_CONTENT_CLAIMS = 128
_DATE_RE = re.compile(
    rf"\b(?:(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_PATTERN})\.?|({_MONTH_PATTERN})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?)"
    r"(?:,?\s+(\d{4}))?\b",
    re.IGNORECASE,
)
_NUMERIC_DMY_DATE_RE = re.compile(
    r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?!\d)"
)
_NUMERIC_DMY_2DIGIT_RE = re.compile(
    r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{2})(?!\d|[-./]\d)"
)
_NUMERIC_YMD_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_SUPERSESSION_RE = re.compile(
    r"\b(postpon(?:ed|ement)?|reschedul(?:ed|ing)?|instead|now\s+(?:be\s+)?"
    r"(?:held|take place|conducted|applicable|apply)|new date|earlier date|"
    r"previously\s+scheduled|revised schedule|moved to|in place of|"
    r"supersed(?:e|es|ed|ing)|replac(?:e|es|ed|ing) by|amend(?:ed|ment))\b",
    re.IGNORECASE,
)
_SPECIAL_RELATIONS = (
    ("cancelled", re.compile(r"\bcancel(?:led|ed|lation)?\b", re.IGNORECASE)),
    ("corrected", re.compile(r"\b(correction|erratum|corrected|rectif)\w*\b", re.IGNORECASE)),
    ("extended", re.compile(r"\b(extend|extension)\w*\b", re.IGNORECASE)),
)
_BOILERPLATE_RE = re.compile(
    r"^(?:issued\s+by\b|from\s*:|subject\s*:|department\s*:|circular\s+code\s*:|"
    r"publication\s+date\s*:|published(?:\s+date|\s+on)?\s*:|official\s+listing\s*:|"
    r"date\s*:|to all\b|attention\s*:|for queries\b|contact (?:the )?(?:office|registrar)\b|"
    r"office of\b|notification$|circular$|reg\.?$|"
    r"ref(?:erence)?(?:\s+no\.?|\s*:)|no\.?\s*(?:exam\b|[a-z0-9/.-]{5,})|"
    r"exam\s+[a-z0-9]+\s*\(conduct\)\s*/|"
    r"(?:for kind information|copy to\b|dean\(s\)?\b|director\(s\)?\b|"
    r"head\(s\)\b|principal\(s\)\b|all branches\b|"
    r"deputy/assistant registrar\b|this (?:is issued|notification is issued)\b)|"
    r"\d{1,2}(?:st|nd|rd|th)?\s+[a-z]+,?\s+\d{4}$|"
    r"university of [a-z][a-z .'-]+(?: examination)?$)",
    re.IGNORECASE,
)


def _date_values(text: str) -> set[tuple[int, int, int | None]]:
    dates: set[tuple[int, int, int | None]] = set()
    for match in _DATE_RE.finditer(text):
        day = int(match.group(1) or match.group(4))
        month_name = (match.group(2) or match.group(3)).lower()
        month = _MONTHS.get(month_name)
        if month is not None and 1 <= day <= 31:
            dates.add((month, day, int(match.group(5)) if match.group(5) else None))
    for match in _NUMERIC_DMY_DATE_RE.finditer(text):
        day, month, year = (int(part) for part in match.groups())
        if 1 <= month <= 12 and 1 <= day <= 31:
            dates.add((month, day, year))
    for match in _NUMERIC_DMY_2DIGIT_RE.finditer(text):
        day, month, raw_year = (int(part) for part in match.groups())
        if 1 <= month <= 12 and 1 <= day <= 31:
            dates.add((month, day, 2000 + raw_year))
    for match in _NUMERIC_YMD_DATE_RE.finditer(text):
        year, month, day = (int(part) for part in match.groups())
        if 1 <= month <= 12 and 1 <= day <= 31:
            dates.add((month, day, year))
    return dates


@lru_cache(maxsize=1)
def _load_models(embedding_model: str, nli_model: str):
    try:
        from huggingface_hub import snapshot_download
        from huggingface_hub.errors import LocalEntryNotFoundError
        from sentence_transformers import CrossEncoder, SentenceTransformer

        def resolve_cached_source(model_name: str) -> str:
            # Prefer an already cached, immutable snapshot. Passing the repo
            # name directly makes Hugging Face perform online metadata checks
            # even when all weights are present, which breaks offline/local
            # development when DNS is unavailable. If no snapshot is cached,
            # retain the normal first-run download behavior.
            if Path(model_name).expanduser().is_dir():
                return str(Path(model_name).expanduser())
            try:
                return snapshot_download(repo_id=model_name, local_files_only=True)
            except LocalEntryNotFoundError:
                return model_name

        embedding = SentenceTransformer(
            resolve_cached_source(embedding_model), device="cpu"
        )
        nli = CrossEncoder(
            resolve_cached_source(nli_model), device="cpu", max_length=512
        )
        return embedding, nli
    except Exception as exc:  # noqa: BLE001 - report cleanly through the API
        raise SemanticModelUnavailable(
            "The local semantic models could not be loaded. Run the ML dependency "
            "install and allow the model weights to download once."
        ) from exc


class SemanticComparisonModel(ComparisonModel):
    """Sentence embedding retrieval with a local three-way NLI cross-encoder.

    NLI softmax outputs are retained as comparative model scores. They are not
    presented as calibrated probabilities. A separately validated minimum
    score gate is applied by the comparison service.
    """

    family = "semantic"
    name = "semantic-nli-deberta-v3-small"

    def __init__(self, embedding_model: str | None = None, nli_model: str | None = None):
        settings = get_settings()
        self.embedding_model = embedding_model or settings.semantic_embedding_model
        self.nli_model = nli_model or settings.semantic_nli_model
        self._pair_score_cache: OrderedDict[tuple[str, str], dict[str, float]] = OrderedDict()
        self._official_embedding_cache: OrderedDict[str, np.ndarray] = OrderedDict()
        self._disk_cache_loaded = False

    def _disk_cache_path(self) -> Path | None:
        cache_dir = os.environ.get("FINALSAY_EMBEDDING_CACHE_DIR", "").strip()
        if not cache_dir:
            if os.environ.get("PYTEST_CURRENT_TEST"):
                return None
            cache_dir = str(Path(tempfile.gettempdir()) / "finalsay_embedding_cache")
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", self.embedding_model)
        return Path(cache_dir) / f"{slug}.npz"

    def _load_disk_embeddings(self) -> None:
        if self._disk_cache_loaded:
            return
        self._disk_cache_loaded = True
        path = self._disk_cache_path()
        if path is None or not path.exists():
            return
        try:
            with np.load(path, allow_pickle=False) as data:
                if "keys" in data and "vectors" in data:
                    keys_arr = data["keys"]
                    vecs_arr = data["vectors"]
                    for k, vec in zip(keys_arr, vecs_arr):
                        self._official_embedding_cache[str(k)] = np.asarray(vec, dtype=np.float32)
                        if len(self._official_embedding_cache) >= _MAX_EMBEDDING_CACHE:
                            break
        except Exception:  # noqa: BLE001 - corrupt cache must never break inference
            pass

    def _save_disk_embeddings(self) -> None:
        path = self._disk_cache_path()
        if path is None or not self._official_embedding_cache:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            keys_arr = np.asarray(list(self._official_embedding_cache.keys()), dtype=str)
            vecs_arr = np.stack(list(self._official_embedding_cache.values())).astype(np.float32)
            tmp_fd, tmp_name = tempfile.mkstemp(prefix=".emb_", suffix=".npz", dir=str(path.parent))
            os.close(tmp_fd)
            np.savez(tmp_name, keys=keys_arr, vectors=vecs_arr)
            os.replace(tmp_name, path)
        except Exception:  # noqa: BLE001 - disk cache persistence is best-effort
            pass

    def _models(self):
        with _MODEL_LOCK:
            return _load_models(self.embedding_model, self.nli_model)

    def embed(self, texts: list[str]) -> np.ndarray:
        encoder, _ = self._models()
        with _MODEL_LOCK:
            vectors = encoder.encode(
                texts,
                convert_to_numpy=True,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        return np.asarray(vectors, dtype=np.float32)

    @staticmethod
    def _notice_text(notice: "Notice") -> str:
        return "\n".join(
            part
            for part in (
                notice.issuer,
                getattr(notice, "title", None),
                notice.action,
                notice.redacted_text,
                getattr(notice, "supplemental_extracted_text", ""),
            )
            if part
        )

    def rank_candidates(self, submission: "Notice", officials: list["Notice"]):
        if not officials:
            return []
        def _slice_for_embed(raw: str) -> str:
            return (raw[:3500] + "\n" + raw[-1500:]) if len(raw) > 5000 else raw

        texts = [_slice_for_embed(self._notice_text(n)) for n in officials]
        query = _slice_for_embed(self._notice_text(submission))
        query_vector = self.embed([query])[0]
        semantic_scores = self._official_vectors(officials, texts) @ query_vector
        query_tokens = _tokens(query)
        lexical_scores = np.asarray(
            [_jaccard(query_tokens, _tokens(text)) for text in texts], dtype=np.float32
        )
        semantic_rank = np.argsort(np.argsort(-semantic_scores))
        lexical_rank = np.argsort(np.argsort(-lexical_scores))
        denom = max(1, len(officials) - 1)
        results = [
            (
                notice,
                # Embedding rank is the primary retrieval signal. Lexical rank
                # breaks close semantic ties but must not let a long unrelated
                # calendar beat a direct exam-timetable match on token count.
                (
                    0.4
                    * (
                        _SEMANTIC_RANK_WEIGHT
                        * (1.0 - float(semantic_rank[i]) / denom)
                        + (1.0 - _SEMANTIC_RANK_WEIGHT)
                        * (1.0 - float(lexical_rank[i]) / denom)
                    )
                    + 0.6
                    * float(
                        bool(_normalized_title(getattr(submission, "title", None)))
                        and _normalized_title(getattr(submission, "title", None))
                        == _normalized_title(getattr(notice, "title", None))
                    )
                ),
                float(semantic_scores[i]),
            )
            for i, notice in enumerate(officials)
        ]
        ranked = sorted(
            results,
            key=lambda item: (
                _explicit_revision_title_match(
                    getattr(submission, "title", None), getattr(item[0], "title", None)
                ),
                item[1],
            ),
            reverse=True,
        )
        return ranked

    def _official_vectors(self, officials: list["Notice"], texts: list[str]) -> np.ndarray:
        keys = [hashlib.sha256(f"{self.embedding_model}:{text}".encode("utf-8")).hexdigest() for text in texts]
        with _EMBEDDING_CACHE_LOCK:
            self._load_disk_embeddings()
            for key in keys:
                if key in self._official_embedding_cache:
                    self._official_embedding_cache.move_to_end(key)
            missing = list(dict.fromkeys(key for key in keys if key not in self._official_embedding_cache))
            if missing:
                text_by_key = {key: text for key, text in zip(keys, texts)}
                encoded = self.embed([text_by_key[key] for key in missing])
                for cache_key, vector in zip(missing, encoded):
                    self._official_embedding_cache[cache_key] = vector
                    self._official_embedding_cache.move_to_end(cache_key)
                while len(self._official_embedding_cache) > _MAX_EMBEDDING_CACHE:
                    self._official_embedding_cache.popitem(last=False)
                self._save_disk_embeddings()
            return np.stack([self._official_embedding_cache[key] for key in keys])

    def _pair_probabilities(self, premise: str, hypothesis: str) -> dict[str, float]:
        key = (premise, hypothesis)
        with _PAIR_CACHE_LOCK:
            cached = self._pair_score_cache.get(key)
            if cached is not None:
                self._pair_score_cache.move_to_end(key)
                return cached
        _embedding, cross_encoder = self._models()
        with _MODEL_LOCK:
            scores = cross_encoder.predict(
                [(premise[:5000], hypothesis[:5000])],
                apply_softmax=True,
                show_progress_bar=False,
            )[0]
        config = cross_encoder.model.config
        labels = {int(index): str(label).lower() for index, label in config.id2label.items()}
        if len(scores) != 3 or {labels.get(i) for i in range(3)} != {"entailment", "neutral", "contradiction"}:
            raise SemanticModelUnavailable("Unexpected NLI output labels.")
        result = {labels[i]: float(scores[i]) for i in range(len(scores))}
        if not all(0 <= score <= 1 for score in result.values()) or not math.isclose(
            sum(result.values()), 1.0, abs_tol=1e-4
        ):
            raise SemanticModelUnavailable("Invalid NLI probability distribution.")
        with _PAIR_CACHE_LOCK:
            self._pair_score_cache[key] = result
            self._pair_score_cache.move_to_end(key)
            while len(self._pair_score_cache) > _MAX_PAIR_CACHE:
                self._pair_score_cache.popitem(last=False)
        return result

    def classify(self, premise: str, hypothesis: str):
        label, score, rationale, _evidence = self.classify_with_evidence(
            premise, hypothesis
        )
        return label, score, rationale

    def classify_with_evidence(self, premise: str, hypothesis: str):
        official_units = _content_sentences(premise)
        forwarded_units = _content_sentences(hypothesis)
        encoder, _cross_encoder = self._models()
        with _MODEL_LOCK:
            claim_vectors = encoder.encode(
                [*official_units, *forwarded_units],
                convert_to_numpy=True,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        official_vectors = claim_vectors[: len(official_units)]
        forwarded_vectors = claim_vectors[len(official_units) :]
        similarities = official_vectors @ forwarded_vectors.T
        # A single cosine-best pair can be a notice title or a fragment from a
        # wrapped PDF line. Score a small set of close claim pairs with NLI and
        # choose the strongest supported relationship, with cosine as a tie
        # breaker. This avoids letting an unrelated but lexically similar
        # header override a substantive matching claim.
        flat_order = np.argsort(similarities.reshape(-1))[::-1]
        pair_count = min(8, len(flat_order))
        evaluations = []
        for flat_index in flat_order[:pair_count]:
            official_index, forwarded_index = np.unravel_index(
                int(flat_index), similarities.shape
            )
            claim_similarity = float(similarities[official_index, forwarded_index])
            official_claim = official_units[official_index]
            forwarded_claim = forwarded_units[forwarded_index]
            pair_probabilities = self._pair_probabilities(
                official_claim, forwarded_claim
            )
            relation_strength = max(
                pair_probabilities.get("entailment", 0.0),
                pair_probabilities.get("contradiction", 0.0),
            )
            pair_score = 0.85 * relation_strength + 0.15 * claim_similarity
            evaluations.append(
                (pair_score, claim_similarity, official_claim, forwarded_claim, pair_probabilities)
            )
        _pair_score, claim_similarity, official_claim, forwarded_claim, probabilities = max(
            evaluations, key=lambda item: item[0]
        )
        contradiction = probabilities.get("contradiction", 0.0)
        entailment = probabilities.get("entailment", 0.0)
        neutral = probabilities.get("neutral", 0.0)
        top_nli = max(probabilities, key=probabilities.get)
        confidence = probabilities[top_nli]

        # Use dates in the matched claims, not every date in the notice. A
        # notice publication date must not be mistaken for the event date.
        official_dates = _date_values(official_claim)
        forwarded_dates = _date_values(forwarded_claim)
        official_md = {(month, day) for month, day, _year in official_dates}
        official_years = {(month, day): year for month, day, year in official_dates if year is not None}
        dates_conflict = bool(
            official_dates
            and any(
                (month, day) not in official_md
                or (year is not None and (month, day) in official_years and official_years[(month, day)] != year)
                for month, day, year in forwarded_dates
            )
        )
        # Restrict revision cues to extracted substantive claims. A title such
        # as "Revised Schedule" is not evidence that the event date changed;
        # otherwise the UI can report a replacement when both dates match.
        matched_pair = f"{official_claim} {forwarded_claim}"
        update_language = bool(_SUPERSESSION_RE.search(matched_pair))
        official_revision = bool(
            _REVISION_TITLE_RE.search(premise) and _SUPERSESSION_RE.search(premise)
        )
        special_relation = next(
            (
                relation
                for relation, pattern in _SPECIAL_RELATIONS
                if pattern.search(matched_pair)
            ),
            None,
        )

        structured_diffs = compare_structured_facts(premise, hypothesis)
        if claim_similarity < 0.30:
            label = "unresolved"
        elif top_nli == "entailment":
            if structured_diffs or dates_conflict:
                if special_relation in {"cancelled", "corrected", "extended"}:
                    label = special_relation
                elif update_language and (dates_conflict or official_revision):
                    label = "superseded"
                else:
                    label = "contradictory"
                confidence = max(confidence, 0.85)
            else:
                label = "consistent"
        elif top_nli == "contradiction":
            if special_relation in {"cancelled", "corrected", "extended"}:
                label = special_relation
            elif update_language and (dates_conflict or official_revision):
                label = "superseded"
            else:
                label = special_relation or "contradictory"
        else:
            label = "unresolved"

        evidence = [
            f"NLI evidence scores (not calibrated probabilities): entailment {entailment:.3f}, "
            f"contradiction {contradiction:.3f}, neutral {neutral:.3f}.",
        ]
        evidence.append(
            f"Best NLI-supported claim pair (embedding cosine {claim_similarity:.3f}): "
            f"official: ‘{official_claim}’ / forwarded: ‘{forwarded_claim}’."
        )
        if official_dates or forwarded_dates:
            evidence.append(
                "Dates found: official "
                f"{sorted(official_dates) if official_dates else 'none'}; forwarded "
                f"{sorted(forwarded_dates) if forwarded_dates else 'none'}."
            )
        for diff in structured_diffs[:5]:
            if diff.summary not in evidence:
                evidence.append(diff.summary)
        if official_dates or forwarded_dates:
            evidence.append(
                "Dates found: official "
                f"{sorted(official_dates) if official_dates else 'none'}; forwarded "
                f"{sorted(forwarded_dates) if forwarded_dates else 'none'}."
            )
        if update_language and (dates_conflict or official_revision):
            evidence.append("The official notice contains explicit revision or replacement language.")
        rationale = (
            f"Local NLI comparison ranked {top_nli} highest; relationship mapped to {label}. "
            "Scores are model ranking evidence, not calibrated probabilities."
        )
        return label, confidence, rationale, evidence


@lru_cache(maxsize=1)
def get_semantic_model() -> SemanticComparisonModel:
    return SemanticComparisonModel()


def verify_semantic_runtime() -> bool:
    """Run one bounded offline inference canary and cache its verification outcome."""
    global _RUNTIME_CANARY
    try:
        model = get_semantic_model()
        vec = model.embed(["The examination starts on 10 March 2026."])
        if vec.ndim != 2 or vec.shape[0] != 1 or not np.isfinite(vec).all() or not np.any(vec):
            raise SemanticModelUnavailable("Embedding canary produced non-finite values.")
        lbl, conf, _rat, _ev = model.classify_with_evidence(
            "The examination starts on 10 March 2026.",
            "The examination starts on 24 March 2026.",
        )
        if not 0 <= conf <= 1 or lbl != "contradictory":
            raise SemanticModelUnavailable(f"NLI canary produced unexpected result {(lbl, conf)!r}.")
        _RUNTIME_CANARY = {
            "verified": True,
            "detail": f"Bounded embedding and NLI canary verified (label={lbl}, conf={conf:.2f}).",
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }
        return True
    except Exception as exc:  # noqa: BLE001
        _RUNTIME_CANARY = {
            "verified": False,
            "detail": f"Semantic inference canary failed: {type(exc).__name__}",
            "verified_at": None,
        }
        return False


def semantic_model_status() -> dict[str, object]:
    """Inspect local cache and runtime canary status for semantic models without running heavy inference."""
    settings = get_settings()
    details: dict[str, object] = {
        "schema_version": 2,
        "status": "unavailable",
        "model": "semantic",
        "embedding_model": settings.semantic_embedding_model,
        "nli_model": settings.semantic_nli_model,
        "available": False,
        "cached": False,
        "loaded": bool(_load_models.cache_info().currsize > 0),
        "embedding_cached": False,
        "nli_cached": False,
        "inference_verified": bool(_RUNTIME_CANARY.get("verified")),
        "inference_detail": str(_RUNTIME_CANARY.get("detail") or ""),
        "inference_verified_at": _RUNTIME_CANARY.get("verified_at"),
        "error_code": None,
        "detail": "Semantic model cache check pending.",
    }
    try:
        import sentence_transformers  # noqa: F401
        from huggingface_hub import snapshot_download
        from huggingface_hub.errors import LocalEntryNotFoundError

        def _is_cached(name: str) -> bool:
            if Path(name).expanduser().is_dir():
                return True
            try:
                snapshot_download(repo_id=name, local_files_only=True)
                return True
            except LocalEntryNotFoundError:
                return False

        emb_ok = _is_cached(settings.semantic_embedding_model)
        nli_ok = _is_cached(settings.semantic_nli_model)
        cached = emb_ok and nli_ok
        details["embedding_cached"] = emb_ok
        details["nli_cached"] = nli_ok
        details["cached"] = cached
        ready = cached and bool(details["loaded"]) and bool(details["inference_verified"])
        details["available"] = ready
        details["status"] = "ok" if ready else "degraded"
        details["error_code"] = None if ready else ("runtime_unverified" if cached else "cache_missing")
        details["detail"] = (
            "Semantic embedding and NLI weights are cached locally."
            if cached
            else "Semantic model weights are not yet cached locally."
        )
    except ImportError:
        details["status"] = "unavailable"
        details["error_code"] = "ml_dependencies_missing"
        details["detail"] = "ML dependencies (sentence-transformers/torch) are not installed."
    except Exception:  # noqa: BLE001
        details["status"] = "unavailable"
        details["error_code"] = "model_probe_failed"
        details["detail"] = "Semantic model cache probe failed."
    return details


def _normalized_title(title: str | None) -> str:
    """Normalize title punctuation so copied notice headings match reliably."""
    return " ".join(re.findall(r"[a-z0-9]+", (title or "").casefold()))


_REVISION_TITLE_RE = re.compile(
    r"\b(?:revised|revision|corrigendum|correction|corrected|amended|amendment|updated|update)\b",
    re.IGNORECASE,
)


def _explicit_revision_title_match(submission_title: str | None, official_title: str | None) -> bool:
    """Prefer a clearly marked revised notice over its matching original title."""
    submission_base = _REVISION_TITLE_RE.sub(" ", submission_title or "")
    official_base = _REVISION_TITLE_RE.sub(" ", official_title or "")
    return bool(
        _normalized_title(submission_title)
        and _REVISION_TITLE_RE.search(official_title or "")
        and not _REVISION_TITLE_RE.search(submission_title or "")
        and _normalized_title(submission_base)
        and _normalized_title(submission_base) == _normalized_title(official_base)
    )


def _jaccard(left: set[str], right: set[str]) -> float:
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def _content_sentences(text: str) -> list[str]:
    """Strip notice headers/footers and return short substantive claim units."""
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    joined_lines: list[str] = []
    continuation_start = re.compile(
        r"^(?:and|or|but|which|that|who|when|where|will|would|should|could|"
        r"may|might|is|are|was|were|be|been|being|to|for|of|in|on|with|as|from|by)\b",
        re.IGNORECASE,
    )
    incomplete_end = re.compile(
        r"\b(?:and|or|but|for|to|of|in|on|with|as|from|by|which|that|the|a|an)$",
        re.IGNORECASE,
    )
    for line in lines:
        if not line:
            continue
        if joined_lines:
            previous = joined_lines[-1]
            wrap = (
                not re.search(r"[.!?;:]$", previous)
                and not _BOILERPLATE_RE.match(previous)
                and not _BOILERPLATE_RE.match(line)
                and not re.match(r"^(?:date|ref|subject|title|from|issued|deadline)\b\s*[:\-]", line, re.IGNORECASE)
                and (continuation_start.match(line) or incomplete_end.search(previous))
            )
            if wrap:
                joined_lines[-1] = f"{previous} {line}"
                continue
        joined_lines.append(line)
    normalized = "\n".join(joined_lines)
    units = []
    for chunk in re.split(r"\n|(?<=[!?])\s+|(?<=[.])\s+(?=[A-Z])", normalized):
        sentence = re.sub(r"\s+", " ", chunk).strip(" \t:;,.!?-")
        if not sentence or _BOILERPLATE_RE.match(sentence):
            continue
        if sentence.lower().startswith("deadline:"):
            sentence = "The deadline is " + sentence.split(":", 1)[1].strip()
        if len(sentence) >= 12 and len(_tokens(sentence)) >= 3 and sentence not in units:
            units.append(sentence[:500])
    return units[:_MAX_CONTENT_CLAIMS] or [re.sub(r"\s+", " ", text).strip()[:500]]
