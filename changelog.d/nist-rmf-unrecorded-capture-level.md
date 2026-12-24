---
section: Fixed
---

- **The NIST AI RMF export no longer invents a capture level.** MP-2.2 scored a capsule that
  records no capture level as `standard` (0.7), which covered every `nova capture` capsule
  whatever level it was captured at. It is now `value: null`, `not_captured`, so
  `map_score`, `overall_score` and `risk_level` of an existing capsule can change.
