---
section: Changed
---

- **`nova comment add` refuses a sealed capsule.** The comment log is a file the seal does not
  cover, so `nova verify --strict` failed after a comment. It now exits 2 and writes nothing.
