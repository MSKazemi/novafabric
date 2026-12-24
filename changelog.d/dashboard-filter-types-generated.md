---
section: Changed
---

- **The dashboard's types for all three filter routes come from the server's schema.** The OpenAPI document now
  declares the optional `unusable_capsules` that `GET /api/filter/runs` and `GET /api/filter/suggest` already sent, the
  three values of `scope`, and `incomplete_reasons` as left out rather than null. The answers themselves do not change.
