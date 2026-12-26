---
section: Added
---

- **Console reads of the energy and ledger checks and of the knowledge graph (experimental, off by default).**
  With `--console-read`, `energy verify`, `ledger verify`, `kg query` and `kg audit` run from the console.
  `ledger verify` says `verified` only when a public key confirmed the checkpoint; without one it says
  `structure_only`. `energy verify` on a run with no receipt says `no_receipts`, not a pass. A pass for receipts that no
  seal covers carries a warning. `kg audit`
  needs the `audit` scope; `kg query` needs `read`. A console read never opens the graph for writing.
- **`nova energy verify --json` and `nova ledger verify --json`** print the verdict as JSON, with the same
  exit codes. The ledger verdict holds no path and no exception text.
- **`nova ledger verify` tells an unreadable checkpoint from a missing one.** A `checkpoint.json` that is
  there and cannot be read, or a link that leads nowhere, says so, with the same exit code 10. `GET
  /api/runs/{id}/ledger` and the console's ledger panel tell it apart too (`CHECKPOINT_UNREADABLE`).
  A ledger file that may not be read, or a stream name too long for a file, is a failed check, not a
  server error. `exit` is `CHECKPOINT_UNREADABLE` for an unreadable checkpoint.
- **`nova kg query` no longer creates a graph.** With the default path and no graph yet it prints empty
  lists; before, it created an empty store and failed.
