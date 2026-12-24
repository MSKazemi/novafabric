---
section: Added
---

- **A crashed knowledge-graph worker now leaves evidence** (experimental). A segmentation fault
  writes the worker's Python stack to the server's standard error, and each failure logs the sizes
  of the store files.
