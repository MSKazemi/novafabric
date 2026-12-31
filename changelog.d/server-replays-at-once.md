---
section: Changed
---
- One `nova server` process now runs at most `replays.max_concurrent` replays at once
  (default 16; `NOVAFABRIC_SERVER_REPLAYS_MAX_CONCURRENT`). While that many are running,
  `POST /v0/replays` answers `503 server_busy` with `Retry-After` and creates no job. Before,
  each request started one more thread that held its run in memory.
