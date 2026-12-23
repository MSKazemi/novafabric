---
section: Fixed
---

- **An interrupted write no longer damages stored evidence or doubles a human score.** A redaction proof seal, a
  Sigstore bundle or an erasure receipt file is now replaced in one step, so a write that stops part way leaves the
  previous file whole. An annotation submit repeated after the first one was killed reuses the scores already
  appended; a repeat with a different grade is refused. Concurrent score config imports of one version no longer
  fail with a database integrity error.
