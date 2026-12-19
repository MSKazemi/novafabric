---
section: Security
---

- **A dashboard link can be limited, and sessions end.** `nova serve --new-link --scope read` (or
  `operate`) makes a link whose session holds only that scope, through an issued token that can be
  revoked; a link without `--scope` holds `admin` as before. A browser session now also ends after
  30 minutes without a request (the 8-hour limit stays), and `nova serve --end-sessions` ends every
  session and unused link without restarting the server, and revokes the `dashboard-link` tokens that
  scoped links issued (experimental).
