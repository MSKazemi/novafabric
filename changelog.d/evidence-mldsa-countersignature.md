---
section: Added
---

- **Experimental: post-quantum signature for Evidence Bundles.** `nova export-evidence --pq-key`
  writes an ML-DSA-65 signature beside the bundle, and `nova verify --pq-public-key` requires it.
  The bundle and its ed25519 signatures are unchanged.
