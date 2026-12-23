---
section: Added
---

- **A crashed knowledge-graph worker now leaves evidence.** A segmentation fault writes the
  worker's Python stack to the server's standard error, and each failure logs the sizes of the
  store files. The crash while closing a store is not fixed: its cause is not established.
