---
section: Fixed
---

- **`nova audit-log export` no longer passes over a missing log in silence.** It printed `0 entries`
  and exited 0 for a deleted `audit.jsonl`. It now says that there is no log, and exits 3 when the
  host holds a legal hold or a seal bypass made by v0.111.0 or later, which are written only after an
  audit entry. Without such a record, as on a new installation, it still exits 0, and a deleted log
  cannot be told apart.
