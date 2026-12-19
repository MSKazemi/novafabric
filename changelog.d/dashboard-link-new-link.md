---
section: Changed
---

- **A dashboard link works once, so bookmarked and copied links no longer sign in again.** This
  includes `/dashboard?token=…` and `/topology/?token=…` links, which now only have the token removed
  from the address bar. For another link, run `nova serve --new-link` (add `--topology` for the
  topology view, `--port` for another port) with the server's `NOVAFABRIC_HOME`, or paste the token
  into the connect form (experimental).
