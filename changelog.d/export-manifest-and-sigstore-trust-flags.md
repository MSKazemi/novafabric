---
section: Fixed
---

- **Batch export manifests and Sigstore answers now carry the capsule's trust flags.** The export
  manifest records, per member, whether a seal was verified and whether the capture was incomplete
  or tampered with; `nova verify` on the manifest prints the flags and `--strict` fails on them.
  `nova verify --backend sigstore` and `POST /api/seal/sigstore/verify` no longer pass a capsule
  whose seal fails or whose capture is incomplete or tampered, even when the signature holds. If a
  script relied on that passing, check the capsule with `nova verify` and capture it again.
