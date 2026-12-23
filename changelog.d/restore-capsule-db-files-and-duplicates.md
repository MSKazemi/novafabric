---
section: Fixed
---

- **A restore no longer reports failure because a capsule holds a file named `*.db` or `*.duckdb`**
  that is not a database. The `verify-state-dbs` step now opens only NovaFabric's own stores.
- **A restore says when two copies of one capsule file met.** A set can hold `<home>/capsules` and an
  external capsule store; restored into one directory, the later copy replaced the other without a
  word. The `extract` step now counts and names those files.
