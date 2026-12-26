---
section: Added
---

- **The Ray attempts report says what its attempts did (experimental).** `aggregate_ray_attempts`
  adds `not_successful`, `repeated_logical_ids` and `logical_ids_without_success`, so a `complete`
  report over failed, cancelled or repeated calls no longer looks like one success each;
  `completeness` itself is unchanged. It and `aggregate_train_workers` add `attempts_observed:
  lower_bound`: an attempt that left no capsule cannot be seen.
