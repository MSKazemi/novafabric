---
section: Fixed
---

- **`nova rollback` no longer says that versions were skipped when none were.** Restoring an archived version printed
  "one or more intermediate production versions were already archived and were skipped", even with only two versions.
  It now says that the restored version was archived before the rollback.
