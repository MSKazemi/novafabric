---
section: Fixed
---

- **Lineage queries no longer read an unknown ref or a depth limit as "nothing there".**
  `/api/lineage/provenance` and `blast-radius` resolve a bare `name@version` as the command line
  does, instead of answering an empty list, and they and `replay-chain` return `known`.
  `nova lineage replay-chain` warns about a run the graph does not hold, and `root-cause` notes that
  nodes beyond `--depth` were not ranked.
