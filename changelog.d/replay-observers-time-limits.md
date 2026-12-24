---
section: Fixed
---

- **`nova replay` no longer loses a time limit of the replayed program** (works today). An exception
  that a signal handler raised while the replay noted a file write, a connection, a name lookup, a
  started program or an event, such as a limit set with `signal.setitimer`, was dropped, so the
  program could run past its limit. It now stops the operation, as without a replay. An event such
  a limit kept from the log counts as missing. `nova capture` had the same fault while it noted a
  started program.
