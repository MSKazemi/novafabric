---
section: Added
---

- **The maker-checker proposal lists say what the approver decided** (experimental). `GET /v0/seal/{capsule_id}/proposals`
  and `GET /api/seal/{capsule_id}/proposals` return `decision`: `approved`, `rejected`, `unreadable`, or
  `null` when no approval is stored. A rejected proposal, and one whose approval file is damaged, were
  listed as having no approval; the Seal tab now shows "Rejected" and "Unreadable approval" instead of
  "Awaiting approval".
