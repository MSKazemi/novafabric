---
section: Fixed
---

- **`nova verify-envelope` no longer shows the envelope's `keyid` as verified.** It prints the id of
  the key the signature verified under, and labels the envelope's own unsigned `keyid` as
  unverified.
- **`nova provenance show` and `output` label stored verdicts** (experimental). Both say the values
  are as stored in `capsule.yaml` and not rechecked; their JSON adds `verdicts_rechecked: false`.
