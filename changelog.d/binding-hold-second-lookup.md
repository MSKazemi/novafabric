---
section: Fixed
---

- **Erasure with a custom capsule store: a second hold check no longer demands a default store
  that does not exist.** With `NOVAFABRIC_CAPSULE_DIR` unset and no `$NOVAFABRIC_HOME/capsules`,
  any holding retention binding, even one that matched nothing, could make `nova pii erase` and
  `nova retention apply` keep a subject's key.
