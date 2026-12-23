---
section: Fixed
---

- The judge agreement gate no longer passes a judgment that holds no results, and an
  assurance report with no checks is FAIL, not PASS (library API; works today).
- `nova safety-case build`: an eval with no consensus verdict no longer makes a claim
  SUPPORTED (experimental).
- `nova assure-coverage` exits 2 on a misspelled document key, as `nova assure-case`
  does (experimental).
