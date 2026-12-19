---
section: Changed
---

- **A write that adds to a sealed capsule says so.** Comments, dataset facets, lineage, asset
  consumption, energy receipts and C2PA exports that add a file the seal does not cover, a score
  file you name inside a sealed capsule (`--scores-file`), and a new capsule created under a sealed
  one, now log one warning: `nova verify --strict` fails on such a capsule. Scores for a sealed
  capsule itself go to the score store and leave it unchanged.
