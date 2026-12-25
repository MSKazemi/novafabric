---
section: Fixed
---

- `nova serve` reads a run from the directory it found for it: when that directory changes while the run is being
  read, `GET /api/runs/{run_id}`, its file route and the console read operations answer **409**.
