---
section: Security
---

- **The API docs pages run no script and load nothing from another host.** `/api/docs` of
  `nova serve` and `/docs` of `nova server` were Swagger UI pages that loaded their script from a
  CDN. Each is now a short page without script, served with `script-src 'none'`.
  `/docs/oauth2-redirect`, which belonged to Swagger UI, is gone from both.
