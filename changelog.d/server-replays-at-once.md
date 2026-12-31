---
section: Changed
---
- One `nova server` process now runs at most 16 replays at once. While 16 are running,
  `POST /v0/replays` answers `503 server_busy` with `Retry-After` and creates no job. Before,
  each request started one more thread that held its run in memory.
