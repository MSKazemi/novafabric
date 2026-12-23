---
section: Fixed
---

- **More readers treat a removed seal as a broken one, not as "never sealed" (experimental).**
  For a capsule whose `.seal/` is gone with nothing explaining it: a score is refused instead of
  being written into the capsule, `nova audit` reports `seal_invalid` with reason `seal_removed`,
  the run lists of `nova serve` say `seal_invalid`, a run tree marks the node's membership
  unverified and its status `unknown`, and a safety case contests a seal claim. The trust radar
  fails its Signature axis, and `nova forensics timeline` lists a cited capsule as `failed`.
