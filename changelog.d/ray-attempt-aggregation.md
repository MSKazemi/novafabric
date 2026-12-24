---
section: Added
---

- **Ray attempt capsules can be grouped by logical operation (experimental).**
  `novafabric.evidence.ray_attempts.aggregate_ray_attempts` reads capsules without changing them,
  counts a redelivery once, refuses one capsule id with two digests, and reports completeness as
  `complete`, `partial` or `unknown` against an expected set you supply. A capsule that lacks a file
  its manifest lists, or holds other bytes, is rejected. Python API only.
