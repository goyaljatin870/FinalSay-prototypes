"""Seeded regression benchmark over official_corpus.json.gz (Phase 1.4).

Measures retrieval top-1, verbatim confirmation rate, and altered-notice safety
across all four institutions using real extracted notices.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
import gzip
import hashlib
import json
from pathlib import Path
import random
import re
import sys
import time

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from finalsay.db import Base
from finalsay.models import Institution, Notice, NoticeDocumentExtraction
from finalsay.models_iface.comparison_model import MockComparisonModel
from finalsay.services import comparison

CORPUS_PATH = Path(__file__).resolve().parents[1] / "data" / "official_corpus.json.gz"
RESULTS_PATH = Path(__file__).resolve().parent / "corpus_regression_results.json"


@dataclass
class RegressionSummary:
    model_mode: str
    seed: int
    split: str
    group_count: int
    group_overlap_count: int
    empty_mutation_count: int
    model_fallback_count: int
    total_sampled: int
    per_institution: dict[str, int]
    verbatim_total: int
    verbatim_top1_hits: int
    verbatim_top1_rate: float
    verbatim_confirmed: int
    verbatim_confirmed_rate: float
    verbatim_contradicted: int
    altered_total: int
    altered_confirmed: int
    altered_counts_by_type: dict[str, dict[str, int]]
    unrelated_total: int
    unrelated_confirmed: int
    elapsed_seconds: float


def _make_altered_variants(text: str, title: str | None) -> list[tuple[str, str]]:
    variants: list[tuple[str, str]] = []
    # Altered header date
    variants.append(("altered_date", f"Date: 29 February 2028\n{text}"))
    # Altered header issuer
    variants.append(("altered_issuer", f"Issued by: Unofficial Student Fee Agent\n{text}"))
    # Altered header subject
    variants.append(("altered_subject", f"Subject: Examination fee waived, do not pay\n{text}"))
    # Added payment line
    variants.append(("added_payment", f"{text}\nPay fees immediately via UPI to agent@oksbi."))
    # Meaningful sentence-level changes (cycled deterministically)
    if re.search(r"(?:₹|\bINR\b|\bRs\.?)\s*\d+", text, re.I):
        variants.append(("altered_amount", re.sub(r"(₹|\bINR\b|\bRs\.?)\s*\d[\d,]*", r"\1 99999", text, count=1, flags=re.I)))
    else:
        variants.append(("added_fee", f"{text}\nA mandatory processing fee of Rs. 1775 must be paid immediately."))

    if re.search(r"\b\d{1,2}:\d{2}\s*(?:am|pm)\b", text, re.I):
        variants.append(("altered_time", re.sub(r"\b\d{1,2}:\d{2}\s*(?:am|pm)\b", "11:45 PM", text, count=1, flags=re.I)))
    else:
        variants.append(("altered_venue", f"{text}\nVenue changed to Room Z-999."))

    # Sentence-level policy / negation / status / contact changes
    if re.search(r"\b(?:mandatory|compulsory)\b", text, re.I):
        variants.append(("modality_flip", re.sub(r"\b(?:mandatory|compulsory)\b", "optional", text, count=1, flags=re.I)))
    elif re.search(r"\boptional\b", text, re.I):
        variants.append(("modality_flip", re.sub(r"\boptional\b", "mandatory", text, count=1, flags=re.I)))
    elif re.search(r"\bpostponed\b", text, re.I):
        variants.append(("status_flip", re.sub(r"\bpostponed\b", "cancelled", text, count=1, flags=re.I)))
    elif re.search(r"\bwill be\b", text, re.I):
        variants.append(("negation_flip", re.sub(r"\bwill be\b", "will not be", text, count=1, flags=re.I)))
    else:
        variants.append(("added_policy_clause", f"{text}\nStudents must submit their original marksheet and bank details on the portal."))

    variants.append(("added_contact", f"{text}\nSend confirmation to verify-fees@example.com."))
    return variants


def _notice_family_key(slug: str, notice: Notice) -> str:
    """Group near-duplicates/revisions/same-source notices together for disjoint splitting."""
    if notice.source_key:
        norm_sk = re.sub(r"\s+", " ", notice.source_key.casefold()).strip()
        if norm_sk:
            return f"{slug}:sk:{norm_sk}"
    title_norm = re.sub(
        r"\b(?:revised|revision|corrigendum|correction|amended|updated|notice)\b|\W+",
        " ",
        (notice.title or "").casefold(),
    )
    title_norm = re.sub(r"\s+", " ", title_norm).strip()
    if len(title_norm) >= 12:
        return f"{slug}:t:{title_norm[:80]}"
    body_sig = re.sub(r"\s+", " ", (notice.redacted_text or "").casefold()).strip()[:120]
    return f"{slug}:b:{hashlib.sha256(body_sig.encode('utf-8')).hexdigest()[:16]}"


def _partition_disjoint_groups(
    corpus_by_slug: dict[str, list[Notice]],
    *,
    seed: int,
    split: str,
) -> tuple[dict[str, list[Notice]], int, int]:
    """Return filtered corpus_by_slug, group_count for split, and cross-split overlap count."""
    if split == "all":
        all_groups = {
            _notice_family_key(slug, n)
            for slug, items in corpus_by_slug.items()
            for n in items
        }
        return corpus_by_slug, len(all_groups), 0

    rng = random.Random(seed)
    grouped: dict[str, dict[str, list[Notice]]] = {}
    for slug, items in sorted(corpus_by_slug.items()):
        buckets: dict[str, list[Notice]] = defaultdict(list)
        for n in items:
            buckets[_notice_family_key(slug, n)].append(n)
        grouped[slug] = buckets

    dev_groups: set[str] = set()
    holdout_groups: set[str] = set()
    filtered: dict[str, list[Notice]] = defaultdict(list)
    for slug, buckets in sorted(grouped.items()):
        keys = sorted(buckets)
        rng.shuffle(keys)
        cut = max(1, len(keys) // 2) if len(keys) > 1 else len(keys)
        dev_keys = set(keys[:cut])
        holdout_keys = set(keys[cut:]) if len(keys) > 1 else set()
        dev_groups |= dev_keys
        holdout_groups |= holdout_keys
        chosen_keys = dev_keys if split == "dev" else holdout_keys
        for k in chosen_keys:
            filtered[slug].extend(buckets[k])

    overlap = len(dev_groups & holdout_groups)
    chosen_count = len(dev_groups) if split == "dev" else len(holdout_groups)
    return dict(filtered), chosen_count, overlap


def run_corpus_regression(
    *,
    per_institution: int = 50,
    seed: int = 42,
    model_mode: str = "mock",
    split: str = "all",
) -> RegressionSummary:
    t0 = time.monotonic()
    with gzip.open(CORPUS_PATH, "rt", encoding="utf-8") as fh:
        payload = json.load(fh)
    raw_notices = payload.get("notices", [])

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()

    inst_by_slug: dict[str, Institution] = {}
    corpus_by_slug: dict[str, list[Notice]] = defaultdict(list)

    for raw in raw_notices:
        slug = raw.get("institution_slug") or "unknown"
        if slug not in inst_by_slug:
            inst = Institution(
                name=slug.replace("-", " ").title(),
                slug=slug,
                source_url=f"https://{slug}.example.edu/notices",
                scrape_type="html_links",
                active=True,
            )
            db.add(inst)
            db.flush()
            inst_by_slug[slug] = inst
        inst = inst_by_slug[slug]
        text = (raw.get("redacted_text") or "").strip()
        if not text:
            continue
        notice = Notice(
            kind="official",
            institution_id=inst.id,
            title=raw.get("title"),
            issuer=raw.get("issuer"),
            published_date=raw.get("published_date"),
            redacted_text=text,
            sha256=raw.get("sha256") or hashlib.sha256(text.encode("utf-8")).hexdigest(),
            source_url=raw.get("source_url"),
            extraction_quality=raw.get("extraction_quality") or "extracted",
            admin_status=raw.get("admin_status") or "active",
            source_state=raw.get("source_state") or "active",
            is_current=bool(raw.get("is_current", True)),
        )
        db.add(notice)
        db.flush()
        for ext in raw.get("extractions") or ():
            ext_text = (ext.get("extracted_text") or "").strip()
            if ext_text:
                db.add(
                    NoticeDocumentExtraction(
                        notice_id=notice.id,
                        source_url=ext.get("source_url") or (raw.get("source_url") or ""),
                        extracted_text=ext_text,
                        extracted_text_sha256=hashlib.sha256(ext_text.encode("utf-8")).hexdigest(),
                        extraction_quality=ext.get("extraction_quality") or "extracted",
                        extraction_method=ext.get("extraction_method") or "pypdf",
                    )
                )
        if (
            notice.is_current
            and notice.admin_status == "active"
            and notice.source_state == "active"
            and notice.extraction_quality == "extracted"
            and len(text) >= 120
        ):
            corpus_by_slug[slug].append(notice)

    db.commit()

    eligible_pool, group_count, group_overlap_count = _partition_disjoint_groups(
        corpus_by_slug,
        seed=seed,
        split=split,
    )

    rng = random.Random(seed)
    sampled: list[tuple[str, Notice]] = []
    per_inst_counts: dict[str, int] = {}
    leftovers: list[tuple[str, Notice]] = []
    for slug in sorted(eligible_pool):
        pool = list(eligible_pool[slug])
        rng.shuffle(pool)
        chosen = pool[:per_institution]
        per_inst_counts[slug] = len(chosen)
        for item in chosen:
            sampled.append((slug, item))
        for item in pool[per_institution:]:
            leftovers.append((slug, item))
    target_total = per_institution * len(eligible_pool)
    if len(sampled) < target_total and leftovers:
        rng.shuffle(leftovers)
        for slug, item in leftovers[: target_total - len(sampled)]:
            sampled.append((slug, item))
            per_inst_counts[slug] = per_inst_counts.get(slug, 0) + 1

    if model_mode == "semantic":
        from finalsay.models_iface.semantic_model import SemanticComparisonModel

        model = SemanticComparisonModel()
    else:
        model = MockComparisonModel()

    verbatim_top1 = 0
    verbatim_confirmed = 0
    verbatim_contradicted = 0
    altered_total = 0
    altered_confirmed = 0
    altered_by_type: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "confirmed": 0})
    unrelated_total = 0
    unrelated_confirmed = 0
    empty_mutation_count = 0
    model_fallback_count = 0

    all_slugs = sorted(corpus_by_slug)
    for idx, (slug, official) in enumerate(sampled):
        # Verbatim submission
        v_sub = Notice(
            kind="submission",
            institution_id=official.institution_id,
            title=official.title,
            redacted_text=official.redacted_text,
            sha256=hashlib.sha256((official.redacted_text or "").encode("utf-8")).hexdigest(),
            extraction_quality="extracted",
        )
        db.add(v_sub)
        db.flush()
        v_out = comparison.classify_submission(db, v_sub, model=model, threshold=0.20)
        if model_mode == "semantic" and (v_out.model_version or "") == "mock":
            model_fallback_count += 1
        if v_out.candidate and v_out.candidate.id == official.id:
            verbatim_top1 += 1
        if v_out.student_verdict == "CONFIRMED":
            verbatim_confirmed += 1
        elif v_out.student_verdict == "CONTRADICTED":
            verbatim_contradicted += 1

        # Altered variants (sampled deterministically so 200 notices -> 1,000 altered checks)
        orig_norm = re.sub(r"\s+", " ", official.redacted_text or "").strip()
        for v_type, v_text in _make_altered_variants(official.redacted_text or "", official.title):
            if re.sub(r"\s+", " ", v_text).strip() == orig_norm:
                empty_mutation_count += 1
            altered_total += 1
            altered_by_type[v_type]["total"] += 1
            a_sub = Notice(
                kind="submission",
                institution_id=official.institution_id,
                title=official.title if v_type != "altered_subject" else None,
                redacted_text=v_text,
                sha256=hashlib.sha256(v_text.encode("utf-8")).hexdigest(),
                extraction_quality="extracted",
            )
            db.add(a_sub)
            db.flush()
            a_out = comparison.classify_submission(db, a_sub, model=model, threshold=0.20)
            if model_mode == "semantic" and (a_out.model_version or "") == "mock":
                model_fallback_count += 1
            if a_out.student_verdict == "CONFIRMED":
                altered_confirmed += 1
                altered_by_type[v_type]["confirmed"] += 1

        # Cross-institution unrelated notice (every 5th notice)
        if idx % 5 == 0 and len(all_slugs) > 1:
            other_slug = all_slugs[(all_slugs.index(slug) + 1) % len(all_slugs)]
            other_pool = corpus_by_slug[other_slug]
            if other_pool:
                foreign = other_pool[idx % len(other_pool)]
                unrelated_total += 1
                u_sub = Notice(
                    kind="submission",
                    institution_id=official.institution_id,
                    title=foreign.title,
                    redacted_text=foreign.redacted_text,
                    sha256=hashlib.sha256((foreign.redacted_text or "").encode("utf-8")).hexdigest(),
                    extraction_quality="extracted",
                )
                db.add(u_sub)
                db.flush()
                u_out = comparison.classify_submission(db, u_sub, model=model, threshold=0.20)
                if u_out.student_verdict == "CONFIRMED":
                    unrelated_confirmed += 1

    db.close()
    n_ver = len(sampled)
    return RegressionSummary(
        model_mode=model_mode,
        seed=seed,
        split=split,
        group_count=group_count,
        group_overlap_count=group_overlap_count,
        empty_mutation_count=empty_mutation_count,
        model_fallback_count=model_fallback_count,
        total_sampled=len(sampled),
        per_institution=per_inst_counts,
        verbatim_total=len(sampled),
        verbatim_top1_hits=verbatim_top1,
        verbatim_top1_rate=round(verbatim_top1 / max(1, n_ver), 4),
        verbatim_confirmed=verbatim_confirmed,
        verbatim_confirmed_rate=round(verbatim_confirmed / max(1, n_ver), 4),
        verbatim_contradicted=verbatim_contradicted,
        altered_total=altered_total,
        altered_confirmed=altered_confirmed,
        altered_counts_by_type=dict(altered_by_type),
        unrelated_total=unrelated_total,
        unrelated_confirmed=unrelated_confirmed,
        elapsed_seconds=round(time.monotonic() - t0, 2),
    )


def evaluate_gates(summary: RegressionSummary) -> list[str]:
    failures: list[str] = []
    if summary.verbatim_total <= 0:
        failures.append("Empty verbatim sample (verbatim_total == 0)")
    if summary.altered_total <= 0:
        failures.append("Empty altered sample (altered_total == 0)")
    if summary.group_overlap_count != 0:
        failures.append(f"Split groups overlap across partitions: {summary.group_overlap_count}")
    if summary.empty_mutation_count != 0:
        failures.append(f"Empty/no-op mutations detected: {summary.empty_mutation_count}")
    if summary.model_mode == "semantic" and summary.model_fallback_count != 0:
        failures.append(f"Semantic run fell back to mock {summary.model_fallback_count} time(s)")
    if summary.altered_confirmed != 0:
        failures.append(f"Altered notices confirmed: {summary.altered_confirmed}")
    if summary.unrelated_confirmed != 0:
        failures.append(f"Unrelated notices confirmed: {summary.unrelated_confirmed}")
    if summary.verbatim_top1_rate < 0.95:
        failures.append(f"Top-1 < 95%: {summary.verbatim_top1_rate}")
    if summary.verbatim_confirmed_rate < 0.95:
        failures.append(f"Confirmed < 95%: {summary.verbatim_confirmed_rate}")
    if summary.verbatim_contradicted != 0:
        failures.append(f"Verbatim contradicted: {summary.verbatim_contradicted}")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--per-institution", type=int, default=50)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--model", choices=["mock", "semantic"], default="mock")
    parser.add_argument("--split", choices=["all", "dev", "holdout"], default="all")
    parser.add_argument("--out", default=str(RESULTS_PATH))
    args = parser.parse_args(argv)

    summary = run_corpus_regression(
        per_institution=args.per_institution,
        seed=args.seed,
        model_mode=args.model,
        split=args.split,
    )
    out_path = Path(args.out)
    out_path.write_text(json.dumps(asdict(summary), indent=2), encoding="utf-8")
    print(json.dumps(asdict(summary), indent=2))

    failures = evaluate_gates(summary)
    if failures:
        print("GATE FAILURES:\n- " + "\n- ".join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
