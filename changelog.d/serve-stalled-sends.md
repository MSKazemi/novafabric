---
section: Security
---

- **`nova serve` closes a connection whose response makes no progress, and caps the reports not yet
  sent.** A connection that has taken none of its waiting bytes for 60 seconds is reset
  (`NOVA_SERVE_SEND_TIMEOUT_S`; `0` switches it off); slow clients, large downloads and event streams
  that are progressing are not affected, but a browser download paused longer than that is. On a
  shared server at most 8 reports (`GET /api/diff`, `/api/reports/...`, the RO-Crate export) are
  built or waiting for their readers at once; a further one is a 503 with `Retry-After`
  (`NOVA_SERVE_MAX_UNSENT_REPORTS`). See the [operator guide](docs/operator-guide.md).
