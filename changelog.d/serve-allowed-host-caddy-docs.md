---
section: Fixed
---

- Docs: the installation guide's Caddy example for the dashboard now works. Caddy passes the public `Host`
  header on, which `nova serve` refused with 403; the guide, and the single-host infrastructure notes, list
  that host.
