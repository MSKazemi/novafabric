---
section: Fixed
---

- **Rotating an expired API key is refused** (experimental). It reported success and returned a
  successor with the same end date, which never worked. Create a new key instead. When a key ends
  before the overlap window does, `api-key rotate` now says that both keys expire then.
- **The dashboard no longer shows dormant role rows as in force** (experimental).
  `GET /api/admin/roles` answered `effective_now: true` while `GET /v0/admin/roles` answered
  `false` for the same rows. Both now apply the same rule.
