---
section: Security
---

- **`POST /api/compliance/pii/erase` of `nova serve` follows `NOVA_AI_ACT_RETENTION_MONTHS`
  (experimental).** Without `retention_months` in the request it applied 6 months whatever the server
  was set to, so it could destroy a key inside a longer window, which cannot be undone. It now uses the
  same window as `nova pii erase`, answers 500 and erases nothing when the value cannot be read, and
  names the window and its source in `retention_window`. An explicit `retention_months` works as before.
