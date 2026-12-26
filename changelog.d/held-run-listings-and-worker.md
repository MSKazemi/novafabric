---
section: Fixed
---

- **More of `nova serve` reads only the run directory it resolved.** The knowledge-graph worker,
  `POST /api/capsule-migrate`, the seal check, the safety case, the run comparison, the assurance check
  and the list of recorded replays now read and list through the held directory. A request for a run
  that changes while it is read is answered 409, and a bulk ingest counts that run as failed.
