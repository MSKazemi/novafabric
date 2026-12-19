---
section: Changed
---

- **A sealed capsule no longer takes new scores.** `nova eval score add`, `nova eval offline
  --emit-score`, `nova annotate submit` and `nova score submit` (also `novafabric.scores.submit` and
  the server score endpoints) refuse it and write nothing, because a score added after sealing is
  not covered by the seal. With NovaSeal configured, capture seals every capsule, so score before
  sealing. `nova experiment run` still scores the capsules it captures.
