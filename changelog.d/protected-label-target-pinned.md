---
section: Security
---

- **A protected label can no longer be repointed to unapproved content by unregistering its
  version and registering it again.** `nova unregister` (and `DELETE /api/assets/{name}/{version}`
  on `nova serve`) now refuses a version that a protected label points at, also with `--force`,
  and registration refuses a version that a protected label still points at after it was removed.
  To remove such a version, first move the label to another one with `nova label propose-move`
  and `nova label approve-move`.
