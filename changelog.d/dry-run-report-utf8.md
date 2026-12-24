---
section: Fixed
---

- **A dry-run replay report is written as UTF-8 whatever the locale.** On a server with another
  locale, a tool name with a non-ASCII letter made the dashboard's dry-run replay fail with a 500
  error, as did a name with a lone surrogate on any server. A report that is still not UTF-8 is
  left out, and `dry_run_report_omitted` says so.
