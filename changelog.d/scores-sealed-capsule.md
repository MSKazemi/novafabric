---
section: Changed
---

- **Writing a score no longer breaks a seal.** `nova eval score add`, `nova eval offline
  --emit-score`, `nova annotate submit` and `nova score submit` (also `novafabric.scores.submit` and
  the server score endpoints) write nothing when the capsule's seal covers `scores.jsonl`, or cannot
  say what it covers. A score log the seal does not cover is written as before and reported as added
  after sealing.
