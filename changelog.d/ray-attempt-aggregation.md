---
section: Added
---

- **Ray attempt capsules can be grouped by logical operation (experimental).**
  `novafabric.evidence.ray_attempts.aggregate_ray_attempts` reads capsules without changing them,
  counts a redelivery once, refuses one capsule id with two digests, and reports completeness as
  `complete`, `partial` or `unknown` against an expected set you supply. A capsule that lacks a file
  its manifest lists, or holds other bytes, is rejected. So is one whose seal is broken or known to
  be removed; each attempt says whether it is sealed and by whom. Python API only.
