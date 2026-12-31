---
section: Fixed
---

- `AGELineageStore` (experimental): two processes writing at once could store the same lineage node twice. An insert now runs in one transaction under an advisory lock.
