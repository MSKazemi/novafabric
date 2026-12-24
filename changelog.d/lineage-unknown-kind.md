---
section: Fixed
---

- **`nova lineage` names a wrong `--kind`.** `provenance`, `blast-radius`, `time-travel` and `export-graph` answered
  `Unknown ref` about a node the graph holds when `--kind` had a value that no node has. They now list the valid kinds
  and exit `2`.
