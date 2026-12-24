---
section: Fixed
---

- **A seal bypass is refused while the audit log is damaged (works today).** With a torn or
  unreadable line in the log, `nova seal bypass` and `POST /api/seal/{capsule_id}/bypass` reported
  a new bypass as created, although verification honours none until the log is replaced. They now
  store nothing, exit 1 or answer 503, and name the first damaged line. The documentation has the
  recovery: keep the damaged log, start a new one, create the bypass again.
