---
section: Fixed
---

- **A crash in an attack-path or blast-radius query no longer ends `nova serve`.**
  `POST /api/kg/attack-path` and `POST /api/kg/blast-radius` now build and query their temporary
  graph in a worker process, as the other knowledge-graph operations do, so each request starts
  one and takes about that much longer. A worker that dies or stops responding answers `503` with
  the reason, and a query the graph engine refuses answers `500`; neither is reported as "no
  path" or an empty list. The persistent knowledge graph is not paused by either.
