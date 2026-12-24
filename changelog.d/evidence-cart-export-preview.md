---
section: Added
---

- **The evidence cart shows exactly what an export signs before it signs it** (experimental). The
  confirmation of **Export cart** now lists, per capsule, the statements and the digest that will be
  signed, the id of the signing key or that a new key will be created and where, the files left out
  because the seal does not cover them, and every file the server creates. The new
  `POST /api/evidence/cart/preview` (`admin`) answers it and writes nothing. Its `expect` value can be
  sent with `POST /api/evidence/cart/export`, which then refuses (409 `preview_outdated`) to sign a
  capsule or use a key other than the one previewed. The field is optional: an export without it
  works as before.
