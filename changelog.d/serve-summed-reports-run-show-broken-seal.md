---
section: Fixed
---

- **The cost burn and throughput reports now say when a capsule's seal does not verify, and
  `nova run show` takes a sealed run's status from the signed manifest.** Both reports state
  `seal_invalid_count`, and a `seal_invalid_runs` column says which agent or window holds those
  runs (the totals are unchanged). Beyond the newest 1,000 sealed runs, `seal_unchecked_count`
  and `seal_unchecked_runs` say how many were not checked. `nova run show` without
  `--with-children` no longer takes the status of a sealed child run from `capsule.json`, in
  text or JSON output; it shows `unknown` when the signed manifest cannot be read.
