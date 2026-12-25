---
section: Fixed
---

- **A dashboard action no longer answers `500` when only its audit record fails**, except deleting a
  run. The answer is the action's own with `audit_recorded: false`, so it is not repeated. The
  audited actions now check the audit log before they act and answer `503` when it cannot be
  written. Revoking a token or a role and signing out go ahead all the same, a new token is not
  handed out without its record, and deleting a run still answers `500` (`audit_append_failed`) when
  the capsule was deleted and its record was not written.
