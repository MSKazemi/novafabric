---
section: Fixed
---

- **The NIST AI RMF report no longer scores a run's status as a lifecycle stage.** MG-4.1 looked
  up `status` (`success`, `failure`, `partial`, `aborted`) in a table of stages, so every run with
  a status scored 0.4, a failed one like a successful one, and a capsule with none scored 0.2. It
  now scores only the recorded `deployment_environment`: `production` 1.0, `staging` 0.8,
  `development` 0.5. Otherwise it has no value.
- **What changes in the numbers.** For a capsule with none of those three recorded, `manage_score`
  is now `null` (the console shows MANAGE as `not scored`), and `overall_score` is the mean of the
  remaining functions, so it rises or falls and `risk_level` can change with it. `risk_level` is
  now `low` only when MAP, MEASURE and MANAGE all have a value, so such a capsule rates at best
  `medium`. With `production`, `staging` or `development` recorded, `manage_score` changes
  from 0.4 to 1.0, 0.8 or 0.5. Export again any NIST AI RMF report you rely on.
