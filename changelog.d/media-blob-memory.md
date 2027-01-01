---
section: Fixed
---

- **Large media files in a capsule no longer have to fit in memory** *(experimental)*.
  `nova validate` checks a blob's hash in pieces, and `nova diff --media --perceptual` reports a
  blob over 64 MiB as not compared.
