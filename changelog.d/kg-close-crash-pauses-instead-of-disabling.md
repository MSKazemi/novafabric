---
section: Fixed
---

- **A knowledge-graph worker that dies while closing the store no longer turns the graph off until the server
  restarts.** The graph is paused for 60 seconds, then retried by itself; each further crash in a row doubles the
  pause, up to one hour, and the `503` and the log say when the next try is. Every other worker failure (a crash
  while working, a hang, a store that cannot be opened) still disables the graph until restart. The cause of the
  crash in the Kuzu library is not established.
