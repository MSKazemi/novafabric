---
section: Fixed
---

- **One audit entry that cannot be written no longer loses the entries of the capsules deleted with
  it** (experimental). `nova retention apply` and `POST /v0/capsules/bulk-delete` write the entries of
  up to 20 deletes together. Each is now tried, and nothing more is deleted after that group. The
  sweep then fails with the first error. The bulk delete answers 200 and reports the items
  (`audit_append_failed`, `audit_unavailable`) and a new `audit_errors` count, where it answered 500
  or only logged the loss.
