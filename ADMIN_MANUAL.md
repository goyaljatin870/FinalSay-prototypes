# Administrator & Staff Manual — FinalSay

1. **Admin Dashboard (`/admin/dashboard`)**: Monitor live counts for registered students, official notices, student verification verdicts (`confirmed`, `modified/conflicting`, `open queue`), active polling sources, DB readiness (`/api/health/ready`), and recent verification activity.
2. **Institution Sources (`/admin/sources`)**: Add or update institutional portals, toggle `poll_enabled`, inspect `last_polled_at` and `last_error`, adjust the automatic polling interval, or trigger a manual sync.
3. **Notice Review & Export (`/admin/notices`)**: Search, sort, filter (`active`, `flagged`, `archived`, `rejected`), create/edit official notices, run bulk status updates, or export CSV/JSON notice records.
4. **User Management (`/admin/users`)**: Search users by email/name, filter by role or active status, toggle active status, or assign staff roles (`student`, `reviewer`, `issuer`, `admin`).
5. **Reviewer Queue (`/reviewer/queue`, `/reviewer/case/:id`)**: Adjudicate gated/unresolved submissions with explicit labels and rationales.
6. **Integrity Anchoring (`/admin/provenance`)**: Build daily UTC Merkle roots (`/api/provenance/build`), inspect local hash-chain or Polygon Amoy transaction receipts, and verify notice integrity.
