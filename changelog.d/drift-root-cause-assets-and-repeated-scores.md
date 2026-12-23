---
section: Fixed
---

- **`nova drift root-cause` (experimental) now compares `asset` lineage nodes by default.** Captured
  lineage records models and prompts as `asset`, so a changed one was reported as `no_change`.
- **`nova drift collect` (experimental) averages several scores of one name in a run.** It kept only
  the last, so a later pass could hide an earlier fail from `silent-failure` and `detect`.
