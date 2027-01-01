---
section: Fixed
---
- `nova migrate-to-postgres` no longer reports a verified migration when a second
  registry's `asset_status_history` rows were skipped because another registry's rows
  hold the same ids. The run names the table and exits 1.
