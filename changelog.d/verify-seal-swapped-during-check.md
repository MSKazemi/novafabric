---
section: Fixed
---

- **Capsule verification fails when the seal is replaced while it is being checked.** The signature was
  checked on one read of `.seal/manifest.dsse` and the files on another, so a seal swapped in between
  could pass as valid, or be reported with the name of another signer beside a trusted certificate chain.
  The signature, the signer, the certificate chain, the timestamp and the signed files are now checked
  on the same read, and a report never mixes two seals' signers. `nova verify` and the other callers of
  the same check report `manifest.dsse changed while it was being verified`; run the check again on a
  capsule nothing is writing to.
