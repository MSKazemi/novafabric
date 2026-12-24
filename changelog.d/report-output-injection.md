---
section: Security
---

- **Captured names can no longer inject into report output (works today).** CSV from `/api/reports/*`
  and `nova view run --format csv` prefixes formula-like text cells with `'`; `nova insights` Markdown
  renders lineage references as literal text; `nova query` and `nova view` tables spell control
  characters as escapes instead of sending them to the terminal.
