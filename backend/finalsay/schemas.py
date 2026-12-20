"""Shared Pydantic v2 request/response models."""

from __future__ import annotations

from datetime import date, datetime, timezone
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, TypeAdapter, ValidationError


def _ensure_utc(val: datetime | None) -> datetime | None:
    if val is not None and val.tzinfo is None:
        return val.replace(tzinfo=timezone.utc)
    return val


UtcDatetime = Annotated[datetime, AfterValidator(_ensure_utc)]

_EMAIL_ADAPTER = TypeAdapter(EmailStr)
_LOCAL_EMAIL_REGEX = re.compile(
    r"^[a-zA-Z0-9_.+-]+@(?:localhost|[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.(?:local|internal))$"
)


def normalize_email_address(val: str) -> str:
    """Validate and canonicalize an application email address."""
    cleaned = str(val).strip().lower()
    if not cleaned or len(cleaned) > 255:
        raise ValueError("provide a valid email address")
    if _LOCAL_EMAIL_REGEX.match(cleaned):
        return cleaned
    try:
        return str(_EMAIL_ADAPTER.validate_python(cleaned)).lower()
    except ValidationError as exc:
        raise ValueError("provide a valid email address") from exc


def _strip_string(val: object) -> object:
    if isinstance(val, str):
        return val.strip()
    return val


def _strip_optional_string(val: object) -> object:
    if isinstance(val, str):
        return val.strip() or None
    return val


def _validate_optional_http_url(val: str | None) -> str | None:
    if val is None:
        return None
    parts = urlsplit(val)
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        raise ValueError("source_url must start with http:// or https://")
    return val


def _validate_password_value(val: str) -> str:
    if not val or not val.strip():
        raise ValueError("password cannot be blank")
    if len(val) < 8:
        raise ValueError("password must be at least 8 characters")
    if len(val.encode("utf-8")) > 72:
        raise ValueError("password cannot exceed 72 UTF-8 bytes")
    if not any(ch.isalpha() for ch in val) or not any(ch.isdigit() for ch in val):
        raise ValueError("password must include at least one letter and one digit")
    return val


AppEmail = Annotated[str, AfterValidator(normalize_email_address)]
CleanStr = Annotated[str, BeforeValidator(_strip_string)]
CleanOptionalStr = Annotated[str | None, BeforeValidator(_strip_optional_string)]
PasswordStr = Annotated[str, AfterValidator(_validate_password_value)]
NonBlankOptionalStr = Annotated[str | None, BeforeValidator(_strip_string)]
HttpUrlStr = Annotated[
    str | None,
    BeforeValidator(_strip_optional_string),
    AfterValidator(_validate_optional_http_url),
]


class HealthResponse(BaseModel):
    status: str = "ok"


class ExtractPreviewResponse(BaseModel):
    redacted_text: str
    fields: dict[str, str] = Field(default_factory=dict)
    char_count: int
    source_mode: Literal["pdf", "ocr_image"]


# --- Auth ---

class UserRegister(BaseModel):
    # No ``role`` field: public self-registration always creates a student
    # account. Privileged roles are provisioned only by trusted operator tools.
    email: AppEmail
    password: PasswordStr
    display_name: CleanOptionalStr = Field(default=None, max_length=120)
    institution_id: int | None = None


class StudentInstitutionUpdate(BaseModel):
    institution_id: int


class ProfileUpdate(BaseModel):
    display_name: NonBlankOptionalStr = Field(default=None, min_length=1, max_length=120)
    institution_id: int | None = None


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: PasswordStr


class ForgotPasswordRequest(BaseModel):
    email: AppEmail


class ResetPasswordRequest(BaseModel):
    token: CleanStr = Field(min_length=16, max_length=256)
    new_password: PasswordStr


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: AppEmail
    role: str
    display_name: str | None = None
    institution_id: int | None = None
    active: bool = True
    created_at: UtcDatetime | None = None


class InstitutionChoiceOut(BaseModel):
    id: int
    name: str
    current_notice_count: int = 0
    last_successful_sync_at: datetime | None = None
    is_stale: bool = False


# --- Provenance ---

class MerkleBuildRequest(BaseModel):
    day: str | None = Field(
        default=None, description="Day to build the Merkle root for (YYYY-MM-DD)."
    )


class MerkleBuildResponse(BaseModel):
    root_id: int
    day: str
    root_hash: str
    anchor_kind: str
    anchor_ref: str | None = None
    anchor_chain_id: int | None = None
    anchor_block_number: int | None = None
    anchor_network: str | None = None
    anchor_contract_address: str | None = None
    anchor_issuer_address: str | None = None
    anchor_issuer_id: str | None = None
    anchor_batch_id: str | None = None
    anchor_timestamp: UtcDatetime | None = None
    anchor_submitted_at: UtcDatetime | None = None
    anchor_status: str = "local"
    anchor_error: str | None = None
    leaf_count: int


class VerifyResponse(BaseModel):
    ok: bool
    tamper: bool
    integrity_status: str
    details: dict


# --- Comparison ---

class NoticeDocumentExtractionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source_url: str
    extracted_text: str
    extracted_text_sha256: str
    extraction_quality: str
    extraction_method: str
    extracted_at: UtcDatetime

class ComparisonResponse(BaseModel):
    submission_id: int
    candidate_id: int | None = None
    edge_id: int
    label: str
    confidence: float
    rationale: str
    model: str
    status: str
    gated: bool
    review_case_id: int | None = None
    candidate_score: float | None = None
    candidate_institution: str | None = None
    candidate_issuer: str | None = None
    candidate_notice_date: str | None = None
    candidate_deadline: str | None = None
    candidate_source_url: str | None = None
    candidate_version_no: int | None = None
    candidate_sha256: str | None = None
    candidate_is_current: bool | None = None
    candidate_admin_status: str | None = None
    candidate_source_state: str | None = None
    candidate_text: str | None = None
    candidate_supplemental_extractions: list["NoticeDocumentExtractionOut"] = []
    evidence: list[str] = []
    student_summary: str | None = None
    student_verdict: Literal[
        "CONFIRMED", "CONTRADICTED", "PARTIALLY_SUPPORTED",
        "NOT_FOUND", "NEEDS_MANUAL_VERIFICATION",
    ] = "NEEDS_MANUAL_VERIFICATION"
    verification_status: str = "Requires Manual Verification"
    authenticity_tier: Literal[
        "Verified against an authoritative source",
        "Likely genuine but not independently confirmed",
        "Suspicious",
        "Unverified",
    ] = "Unverified"
    suspicious_signals: list[str] = []
    missing_elements: list[str] = []
    duplicate_submission_id: int | None = None
    detected_differences: list[dict[str, str]] = []
    model_version: str | None = None
    evidence_status: Literal["current", "changed", "unavailable", "unknown"] = "current"
    evidence_changed_reason: str | None = None
    historical_candidate_sha256: str | None = None
    historical_extraction_sha256: str | None = None
    historical_official_text: str | None = None
    submitted_at: UtcDatetime | None = None
    verified_at: UtcDatetime | None = None
    limitations: list[str] = []


# --- Notices ---

class NoticeFieldOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    field_name: str
    value: str | None = None
    confidence: float | None = None


class NoticeSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    institution_id: int | None = None
    title: str | None = None
    published_date: str | None = None
    published_on: date | None = None
    issuer: str | None = None
    notice_date: str | None = None
    deadline: str | None = None
    audience: str | None = None
    source_url: str | None = None
    source_key: str | None = None
    extraction_quality: str = "unknown"
    source_state: str = "active"
    source_last_seen_at: UtcDatetime | None = None
    source_removed_at: UtcDatetime | None = None
    admin_status: str = "active"
    version_no: int = 1
    is_current: bool = True
    previous_version_id: int | None = None
    sha256: str | None = None
    retrieved_at: UtcDatetime | None = None


class NoticeDetail(NoticeSummary):
    submission_mode: Literal["claim", "document", "legacy"] = "legacy"
    action: str | None = None
    redacted_text: str | None = None
    fields: list[NoticeFieldOut] = []
    supplemental_extractions: list[NoticeDocumentExtractionOut] = []


class StudentNoticeItem(NoticeSummary):
    preview: str | None = None


class NoticeMonthCount(BaseModel):
    month: str
    count: int


class FollowedNoticeOut(BaseModel):
    notice: NoticeSummary
    followed_at: UtcDatetime


class CategoryFollowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    institution_id: int
    category_key: str
    category_label: str
    created_at: UtcDatetime


class CategoryFollowCreate(BaseModel):
    category_label: CleanStr = Field(min_length=2, max_length=120)


class StudentNotificationOut(BaseModel):
    id: int
    kind: str
    title: str
    message: str
    notice_id: int | None = None
    previous_notice_id: int | None = None
    notice_title: str | None = None
    previous_notice_title: str | None = None
    source_url: str | None = None
    created_at: UtcDatetime
    read_at: UtcDatetime | None = None
    old_value: str | None = None
    new_value: str | None = None


class StudentNotificationPage(BaseModel):
    items: list[StudentNotificationOut]
    total: int
    unread_count: int
    page: int
    page_size: int


class StudentFollowsOut(BaseModel):
    notices: list[FollowedNoticeOut]
    categories: list[CategoryFollowOut]


class StudentNoticeFeed(BaseModel):
    board_first: bool = False
    institution_id: int
    institution_name: str
    items: list[StudentNoticeItem]
    total: int
    page: int
    page_size: int
    page_count: int
    months: list[NoticeMonthCount]
    undated_count: int


class CandidateOut(BaseModel):
    notice: NoticeSummary
    score: float
    semantic_similarity: float | None = None


# --- Ingestion ---

class FetchResponse(BaseModel):
    created: int
    modified: int = 0
    skipped: int
    removed: int = 0
    errors: int = 0
    institutions: list[dict]


class ScrapeScheduleOut(BaseModel):
    interval_seconds: int
    status: str = "idle"
    last_attempted_at: UtcDatetime | None = None
    last_completed_at: UtcDatetime | None = None
    last_success_at: UtcDatetime | None = None
    next_scheduled_at: UtcDatetime | None = None
    last_error: str | None = None


class ScrapeScheduleUpdate(BaseModel):
    interval_seconds: int = Field(ge=1_800, le=21_600, multiple_of=300)


class AdminNoticeOut(NoticeSummary):
    redacted_text: str | None = None
    admin_review_note: str | None = None
    admin_reviewed_at: UtcDatetime | None = None
    admin_reviewed_by: int | None = None


class AdminNoticePage(BaseModel):
    items: list[AdminNoticeOut]
    total: int
    page: int
    page_size: int


class AdminNoticeReviewUpdate(BaseModel):
    status: Literal["active", "flagged", "archived", "rejected"]
    note: CleanOptionalStr = Field(default=None, max_length=1_000)


class AdminNoticeBulkReview(BaseModel):
    notice_ids: list[int] = Field(min_length=1, max_length=100)
    status: Literal["active", "flagged", "archived", "rejected"]
    note: CleanOptionalStr = Field(default=None, max_length=1_000)


class AdminUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: AppEmail
    role: str
    display_name: str | None = None
    institution_id: int | None = None
    institution_name: str | None = None
    active: bool = True
    created_at: UtcDatetime | None = None


class AdminUserPage(BaseModel):
    items: list[AdminUserOut]
    total: int
    page: int
    page_size: int


class AdminUserUpdate(BaseModel):
    active: bool | None = None
    role: Literal["student", "reviewer", "issuer", "admin"] | None = None


class AdminStatsOut(BaseModel):
    total_users: int
    total_students: int
    active_users: int
    total_official_notices: int
    active_official_notices: int
    flagged_official_notices: int
    archived_official_notices: int
    rejected_official_notices: int
    total_submissions: int
    consistent_submissions: int = 0
    suspicious_submissions: int = 0
    unresolved_submissions: int = 0
    open_review_cases: int
    active_sources: int
    poll_enabled_sources: int
    total_merkle_roots: int


class StudentSubmissionHistoryItem(BaseModel):
    submission_id: int
    title: str | None = None
    submission_mode: str = "legacy"
    institution_id: int | None = None
    institution_name: str | None = None
    preview: str | None = None
    label: str = "unresolved"
    confidence: float = 0.0
    edge_status: str = "unresolved"
    candidate_id: int | None = None
    candidate_title: str | None = None
    created_at: UtcDatetime


class StudentSubmissionHistoryPage(BaseModel):
    items: list[StudentSubmissionHistoryItem]
    total: int
    page: int
    page_size: int


class AdminOfficialNoticeWrite(BaseModel):
    institution_id: int = Field(ge=1)
    title: CleanStr = Field(min_length=3, max_length=500)
    text: CleanStr = Field(min_length=1, max_length=100_000)
    source_url: HttpUrlStr = Field(default=None, max_length=500)
    published_date: CleanOptionalStr = Field(default=None, max_length=80)


class AdminOfficialNoticeRevision(BaseModel):
    title: CleanOptionalStr = Field(default=None, min_length=3, max_length=500)
    text: CleanStr = Field(min_length=1, max_length=100_000)
    source_url: HttpUrlStr = Field(default=None, max_length=500)
    published_date: CleanOptionalStr = Field(default=None, max_length=80)


class InstitutionCreate(BaseModel):
    name: CleanStr = Field(min_length=1, max_length=255)
    slug: CleanStr = Field(
        min_length=1,
        max_length=100,
        pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
    )
    source_url: HttpUrlStr = Field(default=None, max_length=500)
    scrape_type: CleanStr = Field(default="generic_html", min_length=1, max_length=50)
    scrape_enabled: bool = False
    active: bool = True


class InstitutionUpdate(BaseModel):
    name: CleanOptionalStr = Field(default=None, min_length=1, max_length=255)
    source_url: HttpUrlStr = Field(default=None, max_length=500)
    scrape_type: CleanOptionalStr = Field(default=None, min_length=1, max_length=50)
    scrape_enabled: bool | None = None
    active: bool | None = None


class InstitutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    source_url: str | None = None
    scrape_type: str
    scrape_enabled: bool
    active: bool
    backfill_complete: bool = False
    backfill_cursor: str | None = None
    last_successful_fetch: UtcDatetime | None = None
    last_successful_created: int = 0
    last_successful_modified: int = 0
    last_successful_unchanged: int = 0
    latest_notice_created_at: UtcDatetime | None = None
    current_notice_count: int = 0
    extracted_count: int = 0
    listing_only_count: int = 0
    unextractable_count: int = 0
    unknown_extraction_count: int = 0


class IssuerMembershipCreate(BaseModel):
    issuer_email: AppEmail
    institution_id: int


class IssuerMembershipOut(BaseModel):
    user_id: int
    issuer_email: AppEmail
    display_name: str | None = None
    institution_id: int
    institution_name: str
    institution_slug: str
    active: bool


class ScrapeRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    institution_id: int
    status: str
    found: int
    created: int
    modified: int
    unchanged: int
    error: str | None = None
    started_at: UtcDatetime | None = None
    completed_at: UtcDatetime | None = None


class SyncNoticePayload(BaseModel):
    text: str = Field(min_length=1, max_length=250_000)
    source_url: str = Field(default="", max_length=1_000)
    external_id: str | None = Field(default=None, max_length=500)
    metadata: dict[str, object] = Field(default_factory=dict)


class SyncInstitutionBatchRequest(BaseModel):
    institution_slug: CleanStr = Field(min_length=1, max_length=100)
    found: int = Field(default=0, ge=0)
    status: Literal["ok", "partial", "error"] = "ok"
    error: str | None = Field(default=None, max_length=4_000)
    not_modified_count: int = Field(default=0, ge=0)
    snapshot_complete: bool = False
    snapshot_keys: list[str] = Field(default_factory=list)
    student_board_keys: list[str] = Field(default_factory=list, max_length=250)
    snapshot_cursor: str | None = Field(default=None, max_length=500)
    backfill_cursor: str | None = Field(default=None, max_length=500)
    backfill_complete: bool = False
    supports_backfill: bool = False
    notices: list[SyncNoticePayload] = Field(default_factory=list, max_length=500)


class SyncInstitutionBatchResponse(BaseModel):
    status: str
    institution_slug: str
    found: int
    created: int
    modified: int
    skipped: int
    removed: int
    schedule_status: str
    failed_sources: list[str] = Field(default_factory=list)
    last_success_at: UtcDatetime | None = None


# --- Issuer ---

class IssuerPublishRequest(BaseModel):
    text: CleanStr = Field(min_length=1, max_length=100_000)
    institution_id: int | None = None
    institution_slug: CleanOptionalStr = Field(default=None, max_length=100)
    title: CleanOptionalStr = Field(default=None, max_length=500)
    source_key: CleanOptionalStr = Field(default=None, max_length=500)
    source_url: HttpUrlStr = Field(default=None, max_length=500)


# --- Reviewer ---

class ReviewQueueItem(BaseModel):
    case_id: int
    edge_id: int
    status: str
    label: str
    confidence: float
    rationale: str | None = None
    submission: NoticeSummary
    candidate: NoticeSummary | None = None


class ResolveRequest(BaseModel):
    label: str


class ResolveResponse(BaseModel):
    case_id: int
    edge_id: int
    label: str
    edge_status: str
    case_status: str


class BenchmarkPairOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    submission_id: int
    official_id: int
    submission_text: str | None = None
    official_text: str | None = None
    pair_kind: str = "student_comparison"
    institution_name: str | None = None
    left_title: str | None = None
    right_title: str | None = None
    your_label: str | None = None


class BenchmarkPairCreateRequest(BaseModel):
    """Admin curation links a real student submission to its actual candidate."""

    model_config = ConfigDict(extra="forbid")

    submission_id: int = Field(gt=0)
    official_id: int = Field(gt=0)


class BenchmarkPairCreateResponse(BaseModel):
    id: int
    submission_id: int
    official_id: int
    created: bool


class BenchmarkCandidateOut(BaseModel):
    """A real, persisted comparison eligible for blind benchmark curation."""

    submission_id: int
    official_id: int
    institution_name: str
    submission_title: str | None = None
    official_title: str | None = None
    submission_created_at: UtcDatetime
    official_published_date: str | None = None


class BenchmarkStatusOut(BaseModel):
    completed: bool
    pair_count: int
    annotated_count: int


class BenchmarkCompletionOut(BaseModel):
    completed: bool
    pair_count: int
    annotated_count: int


class BenchmarkAnnotateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair_id: int
    label: str


class KappaResponse(BaseModel):
    kappa: float | None = None
    ready: bool = False
    annotators: list[str]
    pairs_compared: int
    per_label: dict
    is_seed_demo: bool = False
