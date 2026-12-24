---
section: Security
---

- **`DEKStore.erase_subject` follows `NOVA_AI_ACT_RETENTION_MONTHS`** (experimental, Python API).
  Called without `retention_months` it applied 6 months whatever the variable said. It now uses the
  same window as `nova pii erase`: the variable, else 6. A window that is not a whole number from 0 to
  1200, given or from the variable, raises `ValueError` and keeps the key. The same holds for a sweep
  started from Python.
