---
section: Fixed
---

- **A bad `NOVA_KG_INGEST_INTERVAL` no longer stops knowledge-graph auto-ingest.** A value such
  as `60s` ended the background task in `nova serve` without a message, and `0` or a negative
  number made it loop without pause. The value is now logged and `60` is used.
