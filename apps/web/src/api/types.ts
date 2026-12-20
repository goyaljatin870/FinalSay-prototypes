// Response/request shapes mirrored from backend/finalsay/schemas.py.

export type Role = 'student' | 'reviewer' | 'admin' | 'issuer'

export const RELATIONSHIP_LABELS = [
  'consistent',
  'contradictory',
  'superseded',
  'corrected',
  'extended',
  'cancelled',
  'unresolved',
] as const

export type RelationshipLabel = (typeof RELATIONSHIP_LABELS)[number]

export interface UserOut {
  id: number
  email: string
  role: Role
  display_name: string | null
  institution_id: number | null
  active?: boolean
  created_at?: string | null
}

export interface InstitutionChoice {
  id: number
  name: string
  current_notice_count: number
  last_successful_sync_at?: string | null
  is_stale?: boolean
}

export interface Token {
  access_token: string
  token_type: string
}

export interface NoticeFieldOut {
  field_name: string
  value: string | null
  confidence: number | null
}

export interface NoticeDocumentExtractionOut {
  source_url: string
  extracted_text: string
  extracted_text_sha256: string
  extraction_quality: string
  extraction_method: string
  extracted_at: string
}

export interface NoticeSummary {
  id: number
  kind: string
  institution_id: number | null
  title: string | null
  published_date: string | null
  published_on: string | null
  issuer: string | null
  notice_date: string | null
  deadline: string | null
  audience: string | null
  extraction_quality: string
  source_url: string | null
  source_key: string | null
  source_state: 'active' | 'removed'
  source_last_seen_at: string | null
  source_removed_at: string | null
  admin_status: 'active' | 'flagged' | 'archived' | 'rejected'
  version_no: number
  is_current: boolean
  previous_version_id: number | null
  sha256: string | null
  retrieved_at: string | null
}

export interface StudentNoticeFeed {
  board_first?: boolean
  institution_id: number
  institution_name: string
  items: StudentNoticeItem[]
  total: number
  page: number
  page_size: number
  page_count: number
  months: { month: string; count: number }[]
  undated_count: number
}

export interface StudentNoticeItem extends NoticeSummary {
  preview: string | null
}

export interface FollowedNotice {
  notice: NoticeSummary
  followed_at: string
}

export interface CategoryFollow {
  id: number
  institution_id: number
  category_key: string
  category_label: string
  created_at: string
}

export interface StudentFollows {
  notices: FollowedNotice[]
  categories: CategoryFollow[]
}

export interface StudentNotification {
  id: number
  kind: string
  title: string
  message: string
  notice_id: number | null
  previous_notice_id: number | null
  notice_title: string | null
  previous_notice_title: string | null
  source_url: string | null
  created_at: string
  read_at: string | null
  old_value: string | null
  new_value: string | null
}

export interface StudentNotificationPage {
  items: StudentNotification[]
  total: number
  unread_count: number
  page: number
  page_size: number
}

export interface NoticeDetail extends NoticeSummary {
  submission_mode: 'claim' | 'document' | 'legacy'
  action: string | null
  redacted_text: string | null
  fields: NoticeFieldOut[]
  supplemental_extractions: NoticeDocumentExtractionOut[]
}

export interface CandidateOut {
  notice: NoticeSummary
  score: number
  semantic_similarity?: number | null
}

export interface DetectedDifference {
  category: string
  label: string
  official: string
  submitted: string
  summary: string
}

export interface ExtractPreviewResponse {
  extracted_text: string
  extraction_method: string
  character_count: number
}

export interface ComparisonResponse {
  submission_id: number
  candidate_id: number | null
  edge_id: number
  label: RelationshipLabel
  confidence: number
  rationale: string
  model: string
  status: string
  gated: boolean
  review_case_id: number | null
  candidate_score?: number | null
  candidate_institution?: string | null
  candidate_issuer?: string | null
  candidate_notice_date?: string | null
  candidate_deadline?: string | null
  candidate_source_url?: string | null
  candidate_version_no?: number | null
  candidate_sha256?: string | null
  candidate_is_current?: boolean | null
  candidate_admin_status?: string | null
  candidate_source_state?: string | null
  candidate_text?: string | null
  candidate_supplemental_extractions?: NoticeDocumentExtractionOut[]
  evidence?: string[]
  student_summary?: string | null
  student_verdict?: 'CONFIRMED' | 'CONTRADICTED' | 'PARTIALLY_SUPPORTED' | 'NOT_FOUND' | 'NEEDS_MANUAL_VERIFICATION'
  authenticity_tier?:
    | 'Verified against an authoritative source'
    | 'Likely genuine but not independently confirmed'
    | 'Suspicious'
    | 'Unverified'
  verification_status?: string
  suspicious_signals?: string[]
  missing_elements?: string[]
  duplicate_submission_id?: number | null
  detected_differences?: DetectedDifference[]
  model_version?: string | null
  evidence_status?: 'current' | 'changed' | 'unavailable' | 'unknown'
  evidence_changed_reason?: string | null
  historical_candidate_sha256?: string | null
  historical_extraction_sha256?: string | null
  historical_official_text?: string | null
  submitted_at?: string | null
  verified_at?: string | null
  limitations?: string[]
}

export interface VerifyResponse {
  ok: boolean
  tamper: boolean
  integrity_status:
    | 'VERIFIED'
    | 'TAMPERED'
    | 'NOT_ANCHORED'
    | 'PENDING'
    | 'VERIFICATION_UNAVAILABLE'
    | 'LOCAL_VERIFIED'
  details: Record<string, unknown>
}

export interface MerkleBuildResponse {
  root_id: number
  day: string
  root_hash: string
  anchor_kind: string
  anchor_ref: string | null
  anchor_chain_id: number | null
  anchor_block_number: number | null
  anchor_network: string | null
  anchor_contract_address: string | null
  anchor_issuer_address: string | null
  anchor_issuer_id: string | null
  anchor_batch_id: string | null
  anchor_timestamp: string | null
  anchor_submitted_at: string | null
  anchor_status: string
  anchor_error: string | null
  leaf_count: number
}

export interface InstitutionOut {
  id: number
  name: string
  slug: string
  source_url: string | null
  scrape_type: 'fixture' | 'thapar_html' | 'nitj_api' | 'iitb_html' | 'vtu_examination' | 'du_examination' | 'mumbai_circulars' | 'generic_html' | string
  scrape_enabled: boolean
  active: boolean
  backfill_complete: boolean
  backfill_cursor: string | null
  last_successful_fetch: string | null
  last_successful_created: number
  last_successful_modified: number
  last_successful_unchanged: number
  latest_notice_created_at?: string | null
  current_notice_count: number
  extracted_count: number
  listing_only_count: number
  unextractable_count: number
  unknown_extraction_count: number
}

export interface IssuerMembershipOut {
  user_id: number
  issuer_email: string
  display_name: string | null
  institution_id: number
  institution_name: string
  institution_slug: string
  active: boolean
}

export interface BenchmarkCandidateOut {
  submission_id: number
  official_id: number
  institution_name: string
  submission_title: string | null
  official_title: string | null
  submission_created_at: string
  official_published_date: string | null
}

export interface InstitutionFetchResult {
  slug: string
  name: string
  found: number
  created: number
  modified: number
  skipped: number
  removed: number
  status: string
  error: string | null
}

export interface FetchResponse {
  created: number
  modified: number
  skipped: number
  removed: number
  errors: number
  institutions: InstitutionFetchResult[]
}

export interface AdminNotice extends NoticeSummary {
  redacted_text: string | null
  admin_review_note: string | null
  admin_reviewed_at: string | null
  admin_reviewed_by: number | null
}

export interface AdminOfficialNoticeWrite {
  institution_id: number
  title: string
  text: string
  source_url?: string | null
  published_date?: string | null
}

export interface AdminNoticePage {
  items: AdminNotice[]
  total: number
  page: number
  page_size: number
}

export interface ScrapeSchedule {
  interval_seconds: number
  status: string
  last_attempted_at: string | null
  last_completed_at: string | null
  next_scheduled_at: string | null
  last_error: string | null
}

export interface ScrapeRunOut {
  id: number
  institution_id: number
  status: string
  found: number
  created: number
  modified: number
  unchanged: number
  error: string | null
  started_at: string | null
  completed_at: string | null
}

export interface ReviewQueueItem {
  case_id: number
  edge_id: number
  status: string
  label: RelationshipLabel
  confidence: number
  rationale: string | null
  submission: NoticeSummary
  candidate: NoticeSummary | null
}

export interface ResolveResponse {
  case_id: number
  edge_id: number
  label: RelationshipLabel
  edge_status: string
  case_status: string
}

export interface BenchmarkPairOut {
  id: number
  submission_id: number
  official_id: number
  submission_text: string | null
  official_text: string | null
  pair_kind: 'student_comparison' | 'source_revision'
  institution_name: string | null
  left_title: string | null
  right_title: string | null
  your_label: RelationshipLabel | null
}

export interface BenchmarkStatusOut {
  completed: boolean
  pair_count: number
  annotated_count: number
}

export interface KappaResponse {
  kappa: number | null
  ready: boolean
  annotators: string[]
  pairs_compared: number
  per_label: Record<string, unknown>
  is_seed_demo: boolean
}

export interface AdminStats {
  total_users: number
  total_students: number
  active_users: number
  total_official_notices: number
  active_official_notices: number
  flagged_official_notices: number
  archived_official_notices: number
  rejected_official_notices: number
  total_submissions: number
  open_review_cases: number
  active_sources: number
  poll_enabled_sources: number
  total_merkle_roots: number
  consistent_submissions?: number
  suspicious_submissions?: number
  unresolved_submissions?: number
}

export interface AdminActivitySubmission {
  id: number
  title: string | null
  institution_id: number | null
  label: string | null
  status: string | null
  created_at: string | null
}

export interface AdminActivityResponse {
  recent_submissions: AdminActivitySubmission[]
}

export interface AdminUser {
  id: number
  email: string
  role: Role
  display_name: string | null
  institution_id: number | null
  institution_name: string | null
  active: boolean
  created_at: string | null
}

export interface AdminUserPage {
  items: AdminUser[]
  total: number
  page: number
  page_size: number
}

export interface StudentSubmissionHistoryItem {
  submission_id: number
  title: string | null
  submission_mode: string
  institution_id: number | null
  institution_name: string | null
  preview: string | null
  label: RelationshipLabel
  confidence: number
  edge_status: string
  candidate_id: number | null
  candidate_title: string | null
  created_at: string
}

export interface StudentSubmissionHistoryPage {
  items: StudentSubmissionHistoryItem[]
  total: number
  page: number
  page_size: number
}
