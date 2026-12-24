---
section: Security
---

- An unrecognised `NOVA_CAPTURE_LEVEL` now makes no Sigstore or Rekor call and says which values are
  accepted, instead of being treated as `standard` for outbound calls.
- The packaged `dataset_license` policy compares expiry as a time, not as text, and denies a value
  that is not RFC 3339 (a time without an offset included).
