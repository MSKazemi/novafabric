---
section: Fixed
---

- **The dashboard now marks partial results as partial.** A delete that left bytes on the server's
  disk (`residue`) is shown as an incomplete erasure instead of a success, and the erasure status
  view names the stores that are not cleared (`not_erased`). The Home cost card marks a lower-bound
  total and call count, and both cost views say when unreadable runs could not be checked. An eval
  pair that cannot be compared no longer shows a per-metric verdict.
