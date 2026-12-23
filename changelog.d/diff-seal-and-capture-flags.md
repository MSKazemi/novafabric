---
section: Fixed
---

- **`nova diff` and `GET /api/diff` say when a capsule fails its seal check or carries capture
  flags.** A capsule changed after sealing was compared without a word. The CLI now warns on stderr
  (and as a `::warning` annotation), and the JSON answers add `trust` and `trust_warnings`, present
  only when there is something to report. Exit codes are unchanged.
