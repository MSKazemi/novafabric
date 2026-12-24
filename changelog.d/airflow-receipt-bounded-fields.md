---
section: Fixed
---

- **Airflow: an edited receipt with an over-long path or time is rejected** (experimental). The
  receipt id does not cover `capsule_path` and `recorded_at`, so a stored receipt with up to 64 KB of
  other text there was still loaded. It now counts in `rejected`: the path may have 4096 characters,
  and the time must be an ISO 8601 time of at most 40.
