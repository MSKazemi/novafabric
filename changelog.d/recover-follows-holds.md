---
section: Security
---

- **`nova doctor --recover` follows legal holds and WORM locks, and leaves an audit entry**
  (experimental). Recovery replaces the raw files of a killed capture, so a held capsule is now left as
  it is, reported as `held`, and the command exits 1; run it again once the hold is released. Each
  recovery appends one `capsule.rewrite` entry to the audit log. If the log cannot take the entry, the
  capsule is not changed (exit 1).
