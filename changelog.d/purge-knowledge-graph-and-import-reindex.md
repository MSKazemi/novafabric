---
section: Fixed
---

- **A purge or delete now removes the run from the local knowledge graph** (experimental): its
  calls are taken off the edges, edges left with no calls and their then-unused nodes are
  deleted, and its ingest-tracker row goes. The run is found by the manifest `run_id`, also for
  a renamed capsule; while another capsule in the same store has that `run_id`, it stays. Counts
  added without a capsule key (NATS ingest, earlier versions) stay, and graph file free pages
  are not scrubbed. If the graph stays locked or cannot be opened, the capsule is kept and the
  delete fails.
- **The server and dashboard delete routes no longer block the event loop**: deletes run one at
  a time in their own thread, and a bulk delete purges the graph once for the batch.
- **`nova capsule import` no longer writes back the index or lineage rows of a run deleted while
  it was being indexed.**
