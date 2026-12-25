---
section: Fixed
---

- **Two messages now match what happens.** `POST /api/admin/flush-jwks-cache` answered "JWKS cache
  cleared" although `nova serve` holds no such cache; its note now says nothing was cleared and
  names `nova server flush-jwks-cache`. The response fields and status code are unchanged. The
  Policy tab's **Policy Explain** now says it searches the dashboard's audit log, and that
  `nova policy explain` reads the hash-chained log and may show more.
