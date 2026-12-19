---
section: Fixed
---

- **`nova experiment run` writes its dataset provenance before the capsule is sealed.** It was
  added afterwards, so `nova verify --strict` failed on every sealed item capsule. Scores for
  items with an expected value are still added after sealing.
