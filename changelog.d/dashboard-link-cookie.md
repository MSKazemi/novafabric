---
section: Security
---

- **The `nova serve` dashboard link no longer carries the token.** Printed and opened links carry a
  single-use `?ticket=` that expires after 10 minutes. The dashboard and the topology viewer remove
  it from the address bar and exchange it (`POST /api/session`) for an `HttpOnly`, `SameSite=Strict`
  cookie that lasts 8 hours. The cookie counts only on same-origin requests that also carry, as
  `X-Nova-Session`, the page key returned by the exchange; `Authorization: Bearer` clients and the
  CLI are unchanged. A start whose output is not a terminal prints no ticket and no token. Upgrade
  steps: a `/dashboard?token=…` or `/topology/?token=…` link no longer signs in, and a bookmarked
  link does not sign in again after the session ends; open the link `nova serve` printed or paste
  the token into the connect form (experimental).
