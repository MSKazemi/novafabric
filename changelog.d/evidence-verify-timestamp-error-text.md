---
section: Security
---

- **A timestamp check that fails inside the Evidence Bundle verify answer no longer quotes the exception's text.**
  The `errors` list of `POST /api/evidence/{bundle_id}/verify` and the list and detail verdicts now name the
  exception type only, as the neighbouring timestamp messages do.
