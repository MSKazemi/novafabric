---
section: Fixed
---

- **`nova kg` names the extra to install when KùzuDB is missing** (experimental, like the
  command). The hint lost its `[scale-kg]` on the terminal and read `pip install 'novafabric'`;
  `nova kg init`, `ingest` and `build` ended in a traceback instead of a hint.
