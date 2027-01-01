---
section: Fixed
---

- **The Replay workspace view waits its turn like the other readers of a capsule manifest**
  *(experimental)*. `GET /api/runs/{run_id}/replayability` parsed manifests outside that limit, so
  many requests at once could hold many parsed copies in memory. It now answers 503 when too many
  already wait.
