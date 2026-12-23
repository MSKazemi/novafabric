---
section: Security
---

- **`nova retention apply` purges are refused like other capsule deletes (experimental).**
  Any registry's WORM lock, `deletion_mode: prohibited`, unexpired `retention_days` window or
  unreadable policy now skips the purge; before, only `--registry`'s were read. The purge moves
  the capsule aside before erasing it, so a failure to drop its index rows keeps the capsule,
  and `apply` warns about a delete that was killed midway. A failed purge now exits 1, and so does any
  sweep while data from an unfinished delete is still on disk. A sealed capsule's binding window
  is also measured from its signed date.
- **The governed index delete (`delete_runs`) now checks retention policies (experimental):**
  `deletion_mode: prohibited`, unreadable policies, and `retention_days` while the capsule is
  on disk refuse the request.
