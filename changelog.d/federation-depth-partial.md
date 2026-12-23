---
section: Fixed
---

- A federated lineage shard query answered `partial: false` when the depth limit
  or the replay-chain bound left nodes out. It now answers `partial: true`
  (experimental, library-level).
