### Fixed

- `nova retention apply` (experimental): a matching binding with `legal_hold: true` now holds
  the item even when another binding is listed first, its own window has not passed, or
  `--action` selects another action. A `purge` now waits for the policy's `retention_days`
  (`skipped: retention_window`), as `nova capsule delete` does; to purge sooner, lower
  `retention_days`. A purge also removes the capsule's runs-cache and content-search rows,
  and keeps the capsule if they cannot be removed.
