---
section: Fixed
---

- **`nova lineage replay-chain` and the federation shard query now limit the rows of a replay
  chain.** A small branching lineage graph could make them use gigabytes of memory. They return at
  most the nearest 10000 rows from the SQLite store; the command warns on stderr and the shard sets
  `partial` when rows were left out. In `replay-chain --output json`, each row of a partial result,
  including one cut at 100 steps, also has `chain_truncated: true`.
