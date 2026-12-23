---
section: Fixed
---

- **`nova backup create` now includes `<home>/registries/`** (legal holds, WORM locks, retention
  policies). A restore on a new machine used to come back with no holds and report success.
  `nova restore` adds missing files there and never overwrites a live one. Create a new backup set
  to get this coverage.
