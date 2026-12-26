---
section: Fixed
---

- Deleting or purging a capsule no longer reports a complete delete when `NOVA_KG_PATH` names a
  knowledge graph that is not on this host (experimental). The store is named `knowledge-graph` under
  `not_erased`, and `nova capsule delete` and `nova retention apply` exit 4.
