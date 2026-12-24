---
section: Security
---

- **More URL credential parameters are masked**: `refresh_token`, `id_token`, `secret` and
  `X-Goog-Signature`, and parameters that follow an HTML or XML `&amp;` separator.
- **A database password containing `/`, `?` or `#` is now redacted** where a Merkle log location
  is shown, and a location holding `@` is no longer repeated as a plain path.
