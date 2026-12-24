---
section: Security
---

- **`nova restore --force` refuses to leave WORM locks behind (experimental).** When it replaces
  the link to a capsule store, a `worm.db` beside the link target is no longer read. Earlier
  releases went on without a warning. The restore now stops before anything changes (exit 1) if that file has
  an unexpired lock or a legal hold that `<home>/registries/<r>/worm.db` does not have, or cannot
  be read. The refusal names the file, and the backup and restore guide shows how to add the locks
  to the home. If you restored over such a link with an earlier version, add them now.
