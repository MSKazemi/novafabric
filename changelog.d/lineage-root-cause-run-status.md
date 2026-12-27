---
section: Fixed
---

- **`nova lineage root-cause --capsule-dir` sees that an upstream run failed.** Run status and
  error are now read from each run's capsule, so a failed upstream run is named as responsible and
  counts towards failure correlation. Runs whose outcome cannot be read are listed in the new
  `unchecked_runs` field and reported as not checked instead of as error-free. Pass
  `--capsule-dir` to have run status read.
