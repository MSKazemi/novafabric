---
section: Fixed
---

- **One capsule can no longer turn the knowledge graph off.** A capsule that made the worker of `nova serve`
  crash, hang or pass the memory limit was tried again until the graph was disabled for every capsule, also
  after a restart. It is now left out and the ingest goes on. A warning names it and the cause, and
  `nova kg status`, the graph status routes, `POST /api/kg/ingest-all`
  and the dashboard list it, so a missing run is not silent
  ([how it works](docs/cli-reference.md#the-graph-in-nova-serve-isolation-and-recovery)). The graph is still
  paused, and disabled after five failures in a row, when the store itself cannot be used. The edges of one
  capsule are now written in one transaction.
