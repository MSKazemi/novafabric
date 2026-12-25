---
section: Fixed
---

- **The dashboard no longer offers two controls that could never work.** The DB upgrade buttons
  always got a 501, and **Flush JWKS cache** answered "cleared" although `nova serve` checks no
  OIDC tokens and holds no keys to flush. The Storage, Ops and Admin tabs now say why and give
  `nova db upgrade` and `nova server flush-jwks-cache` to copy. The API routes are unchanged.
