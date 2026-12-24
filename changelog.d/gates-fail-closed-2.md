---
section: Fixed
---

- The judge agreement gate no longer passes a judgment that holds no results, and an assurance
  report with no checks is FAIL, not PASS (library API; works today).
- `nova assure-coverage` exits 2 on a misspelled document key, as `nova assure-case` does
  (experimental).
