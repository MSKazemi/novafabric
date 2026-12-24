---
section: Fixed
---

- **Capsule verification fails when the seal is replaced while it is being checked.** The signature was
  checked on one read of `.seal/manifest.dsse` and the files on another, so a seal swapped in between
  could pass as valid. `nova verify` and the other callers of the same check now report
  `manifest.dsse changed while it was being verified`; run the check again on a capsule nothing is writing to.
