---
section: Security
---

- **The `nova serve` dashboard link no longer carries the token.** Printed and opened links carry a
  single-use `?ticket=` that expires after 10 minutes. The dashboard and the topology viewer remove
  it from the address bar and exchange it (`POST /api/session`) for an `HttpOnly`, `SameSite=Strict`
  session cookie (the server ends the session after 8 hours). The cookie counts only on same-origin requests that also carry, as
  `X-Nova-Session`, the page key returned by the exchange; `Authorization: Bearer` clients and the
  CLI are unchanged. A start whose output
  is not a terminal prints no ticket and no token (experimental).
