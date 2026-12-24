---
section: Fixed
---

- **A second `nova rollback` no longer restores the version the first one withdrew.** Without
  `--to`, versions an earlier rollback withdrew are skipped; when none is left the command fails and
  writes nothing. To undo a rollback, name the version with `--to`.
- **`nova rollback` no longer restores by itself a version an operator archived.** A version whose
  last exit from production was `nova promote --to archived` (or the same action over HTTP) is
  skipped. If your release process archives the old version before it promotes the new one, a
  rollback now needs `--to <old version>`; leave the old version in production to keep it automatic.
