---
section: Security
---

- **Every capsule delete now applies the longest retention window of any registry (experimental).**
  The delete routes of `nova server` and `nova serve`, bulk delete and `nova capsule delete` refuse
  with `retention_window_active` a capsule younger than `retention_days` in any registry's
  `retention-policy.yaml`, and name that registry. An age that cannot be read counts as 0. To delete
  anyway, use `nova capsule delete --force`.
- **`nova capsule delete --age-days` can only make the retention check stricter (experimental).**
- **Bulk delete and `nova serve`'s delete route finish a delete that was killed midway (works
  today)**, after the same checks. A refused retry or a bulk `dry_run` changes nothing.
