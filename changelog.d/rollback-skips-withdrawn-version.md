---
section: Fixed
---

- **A second `nova rollback` no longer restores the version the first one withdrew.** Without
  `--to`, versions an earlier rollback withdrew are skipped; when none is left the command fails and
  writes nothing. To undo a rollback, name the version with `--to`. When the status history cannot
  say whether a version was withdrawn, the command writes nothing and asks for `--to`.
