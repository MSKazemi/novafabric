---
section: Fixed
---

- **`nova rollback` after an undone rollback restores the right version.** Rolling back 3.0.0 to 2.0.0
  and undoing it with `--to 3.0.0` marked 2.0.0 as withdrawn, so the next rollback skipped it and
  restored 1.0.0. The version an undo replaces stays eligible; a version that was promoted in between
  does not. When the status history cannot say whether a version was withdrawn, the command writes
  nothing and asks for `--to`.
