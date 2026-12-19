---
section: Changed
---

- **A write that adds to a sealed capsule says so.** Comments, scores, dataset facets, lineage,
  asset consumption, energy receipts and C2PA exports that add a file the seal does not cover, and
  a new capsule created under a sealed one, now log one warning: `nova verify --strict` fails on
  such a capsule. `nova experiment run` logs it for each scored item.
