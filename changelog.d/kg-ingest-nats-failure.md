---
section: Fixed
---

- **`nova kg ingest --source nats` exits `1` when the broker fails.** A refused connection, a
  broken fetch or a missing `nats-py` used to report `Ingested 0 NATS events` and exit `0`.
