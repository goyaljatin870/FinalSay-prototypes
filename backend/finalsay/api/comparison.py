"""Comparison API (design.md section 7).

``POST /api/compare/{submission_id}``: run (or re-run) the configured
ComparisonModel against the best candidate official notice for a submission,
apply confidence gating, persist the relation edge, and return the outcome.
"""

from __future__ import annotations

import json
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from finalsay.auth import ensure_notice_access, require_role
from finalsay.db import get_db
from finalsay.models import Notice, NoticeDocumentExtraction, RelationEdge, ReviewCase, User
from finalsay.schemas import ComparisonResponse
from finalsay.services import comparison

router = APIRouter(prefix="/api/compare", tags=["comparison"])


def build_comparison_response(
    db: Session,
    submission: Notice,
    *,
    outcome: comparison.ComparisonOutcome | None = None,
    candidate: Notice | None = None,
    edge: RelationEdge | None = None,
    review_case: ReviewCase | None = None,
) -> ComparisonResponse:
    """Serialize live or persisted comparison results consistently across endpoints."""
    resolved_candidate = outcome.candidate if outcome is not None else candidate
    resolved_edge = outcome.edge if outcome is not None else edge
    if resolved_edge is None:
        raise ValueError("build_comparison_response requires either outcome or edge")

    candidate_extractions = (
        list(
            db.scalars(
                select(NoticeDocumentExtraction)
                .where(NoticeDocumentExtraction.notice_id == resolved_candidate.id)
                .order_by(NoticeDocumentExtraction.extracted_at.desc())
            ).all()
        )
        if resolved_candidate is not None
        else []
    )

    if resolved_candidate is not None and not getattr(resolved_candidate, "supplemental_extracted_text", None):
        supp_joined = "\n\n".join(
            ext.extracted_text for ext in candidate_extractions if getattr(ext, "extracted_text", None)
        )
        if supp_joined:
            resolved_candidate.supplemental_extracted_text = supp_joined

    if outcome is not None:
        rationale = outcome.rationale
        evidence = outcome.evidence
        student_summary = outcome.student_summary
        student_verdict = outcome.student_verdict
        verification_status = outcome.verification_status
        authenticity_tier = outcome.authenticity_tier
        suspicious_signals = outcome.suspicious_signals
        missing_elements = outcome.missing_elements
        duplicate_submission_id = outcome.duplicate_submission_id
        detected_differences = outcome.detected_differences
        model_version = outcome.model_version or resolved_edge.model or ""
        limitations = outcome.limitations
        candidate_score = outcome.candidate_score
        gated = outcome.gated
        review_case_id = outcome.review_case.id if outcome.review_case else None
        evidence_status = "current"
        evidence_changed_reason = None
        historical_candidate_sha256 = getattr(resolved_edge, "candidate_sha256", None)
        historical_extraction_sha256 = getattr(resolved_edge, "extraction_sha256", None)
        historical_official_text = getattr(resolved_edge, "candidate_text_snapshot", None)
    else:
        rationale = resolved_edge.rationale or "Persisted comparison result."
        evidence: list[str] = []
        if getattr(resolved_edge, "evidence_json", None):
            try:
                parsed_ev = json.loads(resolved_edge.evidence_json)
                if isinstance(parsed_ev, list):
                    evidence = [str(item) for item in parsed_ev]
            except (TypeError, ValueError):
                evidence = []
        if not evidence and rationale:
            evidence = [rationale]

        is_auto_state = resolved_edge.status in {"auto", "unresolved"}
        is_reviewed_state = resolved_edge.status in {"reviewed", "confirmed", "corrected"}
        if getattr(resolved_edge, "student_summary", None) and (is_auto_state or is_reviewed_state):
            student_summary = resolved_edge.student_summary
        elif is_reviewed_state:
            student_summary = (
                resolved_edge.rationale
                or f"Reviewed by moderator: classified as '{resolved_edge.label}'."
            )
        else:
            student_summary = (
                resolved_edge.rationale
                if (resolved_edge.rationale or "").startswith((
                    "The official notice lists ",
                    "A related official notice was found, but FinalSay could not verify",
                    "A related official portal listing was found",
                ))
                else None
            )
        if is_auto_state and getattr(resolved_edge, "student_verdict", None):
            student_verdict = resolved_edge.student_verdict
        elif is_reviewed_state:
            if resolved_edge.label == "consistent":
                student_verdict = "CONFIRMED"
            elif resolved_edge.label in {"contradictory", "superseded", "corrected", "extended", "cancelled"}:
                student_verdict = "CONTRADICTED"
            else:
                student_verdict = "NEEDS_MANUAL_VERIFICATION"
        else:
            student_verdict = comparison.student_verdict_for(
                submission, resolved_candidate, resolved_edge.label, resolved_edge.rationale
            )
        detected_differences = []
        persisted_diffs_raw = getattr(resolved_edge, "detected_differences_json", None)
        used_persisted_diffs = False
        if persisted_diffs_raw is not None:
            try:
                parsed_diffs = json.loads(persisted_diffs_raw)
                if isinstance(parsed_diffs, list):
                    detected_differences = [d for d in parsed_diffs if isinstance(d, dict)]
                    used_persisted_diffs = True
            except (TypeError, ValueError):
                used_persisted_diffs = False

        current_cand_sha = resolved_candidate.sha256 if resolved_candidate is not None else None
        current_ext_sha = comparison.extraction_snapshot_sha256(
            resolved_candidate,
            extractions=candidate_extractions,
        )
        stored_cand_sha = getattr(resolved_edge, "candidate_sha256", None)
        stored_ext_sha = getattr(resolved_edge, "extraction_sha256", None)
        historical_candidate_sha256 = stored_cand_sha
        historical_extraction_sha256 = stored_ext_sha
        historical_official_text = getattr(resolved_edge, "candidate_text_snapshot", None)
        source_drifted = bool(
            resolved_candidate is not None
            and (
                (stored_cand_sha and current_cand_sha and stored_cand_sha != current_cand_sha)
                or (stored_ext_sha is not None and current_ext_sha is not None and stored_ext_sha != current_ext_sha)
            )
        )
        candidate_unavailable = bool(
            resolved_candidate is None
            or resolved_candidate.source_state == "removed"
            or resolved_candidate.admin_status != "active"
        )
        if candidate_unavailable and getattr(resolved_edge, "dst_notice_id", None) != submission.id:
            evidence_status = "unavailable"
            evidence_changed_reason = (
                "The official notice linked to this historical check was removed or moderated after verification."
            )
        elif source_drifted:
            evidence_status = "changed"
            evidence_changed_reason = (
                "The matched official notice or its linked PDF/attachment extraction changed after this verification snapshot was recorded."
            )
        elif stored_cand_sha is None and stored_ext_sha is None and resolved_candidate is not None:
            evidence_status = "unknown"
            evidence_changed_reason = (
                "This legacy verification record does not have immutable source content hashes; re-verify against current records."
            )
        else:
            evidence_status = "current"
            evidence_changed_reason = None

        if not used_persisted_diffs and resolved_candidate is not None and not comparison._has_listing_only_evidence(resolved_candidate):
            import re as _re
            from finalsay.services.fact_diff import compare_structured_facts, strip_scraper_wrappers

            sub_raw = submission.redacted_text or ""
            cand_raw = resolved_candidate.redacted_text or ""
            supplemental = getattr(resolved_candidate, "supplemental_extracted_text", "") or ""
            best_source_text = cand_raw
            if supplemental and len(strip_scraper_wrappers(cand_raw)) < len(supplemental):
                best_source_text = supplemental
            sub_norm = _re.sub(r"\s+", " ", sub_raw).strip()
            cand_full_norm = _re.sub(r"\s+", " ", cand_raw).strip()
            supp_norm = _re.sub(r"\s+", " ", supplemental).strip()
            is_verbatim = bool(
                sub_norm and ((cand_full_norm and sub_norm == cand_full_norm) or (supp_norm and sub_norm == supp_norm))
            )
            if not is_verbatim:
                detected_differences = [
                    d.as_dict()
                    for d in compare_structured_facts(
                        best_source_text,
                        sub_raw,
                        official_title=resolved_candidate.title,
                        official_issuer=resolved_candidate.issuer,
                        submitted_issuer=submission.issuer,
                    )
                ]
        model_version = resolved_edge.model or ""
        limitations = []
        if not used_persisted_diffs and detected_differences:
            limitations.append("These differences were recalculated against the current source because the original comparison is unavailable.")
        if historical_official_text and len(historical_official_text) >= 40_000:
            limitations.append("The stored snapshot is limited to the first 40,000 characters.")
        if resolved_candidate is None:
            limitations.append("No matching official notice was found in the synced institutional corpus.")
        elif comparison._has_listing_only_evidence(resolved_candidate):
            limitations.append("The matched official record is a portal listing without retrieved full-document text.")
        if source_drifted:
            drift_note = (
                "The matched official notice or attachment extraction changed after this verification snapshot was recorded; "
                "re-verify to compare against the latest official text."
            )
            limitations.append(drift_note)
            if drift_note not in evidence:
                evidence.append(drift_note)
        if detected_differences and student_verdict == "CONFIRMED" and is_auto_state:
            student_verdict = "NEEDS_MANUAL_VERIFICATION"
            student_summary = (
                "Factual differences were detected against the current source record; "
                "this submission requires re-verification before confirmation."
            )
            limitations.append("Confirmation withheld because detected differences conflict with a confirmed verdict.")
        if model_version == "exact-match":
            limitations.append("The text matched directly. No NLI classification was performed.")
        elif model_version == "mock":
            limitations.append("Evaluated with the deterministic rule-based engine rather than the semantic NLI model.")
        else:
            limitations.append("Similarity and NLI scores are model ranking evidence, not calibrated authenticity probabilities.")
        if resolved_edge.status == "unresolved":
            limitations.append("Confidence or evidence ambiguity triggered manual reviewer gating.")
        verification_status, authenticity_tier, suspicious_signals, missing_elements, duplicate_submission_id = (
            comparison.verification_audit_for(
                db,
                submission,
                resolved_candidate,
                resolved_edge.label,
                rationale,
                student_verdict,
                evidence=evidence,
            )
        )
        if duplicate_submission_id is not None:
            dup_note = f"Duplicate notice check: content hash matches earlier submission #{duplicate_submission_id}."
            if dup_note not in evidence:
                evidence.append(dup_note)
        candidate_score = getattr(resolved_edge, "candidate_score", None)
        gated = resolved_edge.status == "unresolved"
        review_case_id = review_case.id if review_case else None

    return ComparisonResponse(
        submission_id=submission.id,
        candidate_id=resolved_candidate.id if resolved_candidate else None,
        edge_id=resolved_edge.id,
        label=resolved_edge.label,
        confidence=resolved_edge.confidence,
        rationale=rationale,
        model=resolved_edge.model or "",
        status=resolved_edge.status,
        gated=gated,
        review_case_id=review_case_id,
        candidate_score=candidate_score,
        candidate_institution=(
            resolved_candidate.institution.name
            if resolved_candidate and resolved_candidate.institution
            else None
        ),
        candidate_issuer=resolved_candidate.issuer if resolved_candidate else None,
        candidate_notice_date=resolved_candidate.notice_date if resolved_candidate else None,
        candidate_deadline=resolved_candidate.deadline if resolved_candidate else None,
        candidate_source_url=resolved_candidate.source_url if resolved_candidate else None,
        candidate_version_no=resolved_candidate.version_no if resolved_candidate else None,
        candidate_sha256=resolved_candidate.sha256 if resolved_candidate else None,
        candidate_is_current=resolved_candidate.is_current if resolved_candidate else None,
        candidate_admin_status=resolved_candidate.admin_status if resolved_candidate else None,
        candidate_source_state=resolved_candidate.source_state if resolved_candidate else None,
        candidate_text=resolved_candidate.redacted_text if resolved_candidate else None,
        candidate_supplemental_extractions=candidate_extractions,
        evidence=evidence,
        student_summary=student_summary,
        student_verdict=student_verdict,
        verification_status=verification_status,
        authenticity_tier=authenticity_tier,
        suspicious_signals=suspicious_signals,
        missing_elements=missing_elements,
        duplicate_submission_id=duplicate_submission_id,
        detected_differences=detected_differences,
        model_version=model_version,
        evidence_status=evidence_status,
        evidence_changed_reason=evidence_changed_reason,
        historical_candidate_sha256=historical_candidate_sha256,
        historical_extraction_sha256=historical_extraction_sha256,
        historical_official_text=historical_official_text,
        submitted_at=getattr(submission, "created_at", None),
        verified_at=getattr(resolved_edge, "created_at", None),
        limitations=limitations,
    )


@router.post("/{submission_id}", response_model=ComparisonResponse)
def compare(
    submission_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("student", "admin")),
) -> ComparisonResponse:
    submission = db.get(Notice, submission_id)
    if submission is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"notice {submission_id} not found",
        )
    if submission.kind != "submission":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="comparison requires a submission notice",
        )
    ensure_notice_access(submission, current_user)

    try:
        outcome = comparison.classify_submission(db, submission)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return build_comparison_response(db, submission, outcome=outcome)
