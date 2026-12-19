---
section: Security
---

- **Refusals of the compliance audit and EU AI Act export routes, and of `POST /v0/evidence`, no
  longer repeat the underlying error.** They answer with the same status, a
  short fixed message and an error reference; the detail is in the server log.
