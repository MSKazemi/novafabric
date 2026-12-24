---
section: Fixed
---

- **A slow webhook receiver can no longer hold the caller (experimental).** The webhook timeout
  (`NOVA_EVENTS_TIMEOUT_S`, default 5 seconds) now bounds each whole attempt, not each read. It is
  capped at 60 seconds, and a value that is not a positive number uses the default. This also applies
  to alert and server webhooks. The name lookup is outside the deadline.
