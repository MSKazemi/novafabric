---
section: Fixed
---

- **A knowledge-graph worker can no longer use up the server's memory** (Linux). Closing a damaged store can
  take memory without end. `nova serve` now stops a worker that uses more than 4096 MiB, treats it like any
  other crash at that point, and advises to
  [rebuild the store](docs/cli-reference.md#the-graph-in-nova-serve-isolation-and-recovery). A purge that is
  stopped this way is reported as failed. `NOVAFABRIC_KG_WORKER_MAX_MB` changes the limit; a value
  that is not a whole number of at least 512 is refused at start (exit `2`). A long ingest of many new edges, for which KuzuDB also keeps memory, now goes on in a new
  worker instead of growing in one.
