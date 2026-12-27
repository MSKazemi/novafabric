---
section: Fixed
---

- **A password that `capsule.yaml` holds in a list, a `value` field or a wrapper is now masked.** Some
  manifest shapes of a password were neither masked nor refused and were sealed as written. Capsules
  sealed earlier are unchanged: check their `capsule.yaml` if a manifest held a password.
