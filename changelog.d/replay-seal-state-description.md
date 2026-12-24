---
section: Changed
---

- **The replay result schema says all that `capsule_seal.state: invalid` covers** (works today): also a seal that was
  removed without a record, and, for `mocked` and `intervention`, a capsule without a seal while the NovaSeal
  configuration cannot be used. Only the description changed; every document that was valid still is.
