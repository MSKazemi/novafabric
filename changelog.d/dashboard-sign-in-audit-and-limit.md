---
section: Security
---

- **`nova serve` records dashboard sign-ins and limits refused ones.** `session.sign_in`,
  `session.sign_out` and `session.refused` go to the dashboard audit log, without anything that
  was presented. After 10 refused sign-ins within 60 seconds from one address,
  `POST /api/session` answers `429` with `Retry-After`; a fresh link still signs in. All loopback
  addresses count as one, so another local user can block token sign-in from the same machine. Behind a
  reverse proxy, name it in `FORWARDED_ALLOW_IPS`, or all clients share one limit.
