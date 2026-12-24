---
section: Fixed
---

- **Ray capture (experimental), from 0.125.0:** attempt aggregation no longer reports `complete`
  from a capsule that records a finalization error; `record_checkpoint` keeps the digest when
  `ref` cannot be parsed, and also removes query and userinfo from host-less and scheme-less URLs.
