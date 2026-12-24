---
section: Fixed
---
- **`nova doctor` no longer gives the all-clear for something it could not read** (works today).
  `--recover` said that no capsule needs recovery when the capsule store was a file, had no read
  permission or was a broken link, and skipped a capsule directory it could not open; it now exits 1
  and names it. `--check-tokens` said that no secret is stored in cleartext when the token store was
  a broken link or held a damaged record, which can still contain one; it now exits 1.
