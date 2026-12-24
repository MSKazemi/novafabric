---
section: Fixed
---

- **A knowledge-graph worker that crashes while closing the store no longer turns the graph off when
  its work was saved.** The server reads the store again in up to three new workers. If one can, the
  finished write counts and the graph stays on; if none can, the graph is paused as before. The crash
  is logged and `nova doctor` reports the count. One cause is now known: releases before 0.115.0
  could open the store twice in one process and damage it. This change does not repair such a store:
  [rebuild it](docs/cli-reference.md#the-graph-in-nova-serve-isolation-and-recovery) if one of
  those releases ever wrote to it.
