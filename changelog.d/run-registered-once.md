---
section: Fixed
---

- **The Postgres metadata store keeps a run once when two writers register it at the same moment.**
  Both rows were stored, so the store listed the run twice and a delete reported two rows, or the
  second writer failed when both gave the same start time. The first registration now wins, and other
  runs do not wait. `nova db migrate-to-postgres` running next to a server had the same gap. A run
  that is already stored twice now reads and deletes as one, by its earliest start time.
