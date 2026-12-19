---
section: Security
---

- **The dashboard's Content-Security-Policy no longer allows `'unsafe-eval'`.** The run inspector's
  schema validators are now compiled when the dashboard is built, not in the browser, so
  `nova serve` sends `script-src 'self'` plus the hashes of the served inline scripts on every page.
