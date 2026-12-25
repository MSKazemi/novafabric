---
section: Fixed
---

- **The erasure panels of the dashboard say what the server could not read** (experimental). **Check Erasure Status**
  printed each request as JSON, with the receipt that names the subject, and did not point out a request in the
  state `UNKNOWN`. It now shows each one in words, says that an `UNKNOWN` request may be in any state, and counts the
  requests that cannot be read. When keys stay that may be the same subject's (`unreadable_keys`), neither panel
  shows the erasure as complete ([dashboard](docs/dashboard.md)).
