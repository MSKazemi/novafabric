---
section: Fixed
---

- **A legal hold is placed or released only when the audit log can take the record.** Otherwise
  `nova hold` exits 1 and the dashboard API answers 503, and nothing changes. A record lost after
  the change is reported instead of a bare error. A seal bypass, a sign-in or a sign-out whose
  dashboard record was not written now says `audit_recorded: false`, and a trace ingest no longer
  fails after storing its data when its record cannot be written. While the audit log cannot be
  written, new holds are refused too.
