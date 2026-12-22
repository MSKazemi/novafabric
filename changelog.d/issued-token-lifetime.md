---
section: Added
---

- **An issued token can carry a lifetime (experimental, store only).** The token store accepts an optional
  `ttl_s` and records `expires_at`; once it has passed, the token is no longer found, so it opens nothing, and a
  stream or download ticket it minted ends with it. `GET /api/admin/tokens` lists `expires_at` for such a token.
  A record without one never expires, as before. Nothing mints a token with a lifetime yet: the command, route
  and viewer that use it are planned.
