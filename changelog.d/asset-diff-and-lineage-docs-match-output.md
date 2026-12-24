---
section: Fixed
---

- **The docs for `nova asset diff` and `nova lineage` show what the commands print and accept.** The JSON of
  `nova asset diff` has no `has_changes` key (use `identical`; `nova diff` has both), and an asset from the local
  registry is `local:<name>@<version>` in the lineage graph, not `registry:…`.
