---
section: Security
---

- **The `/api/docs` page of `nova serve` runs no script and loads nothing from another host.** It
  was a Swagger UI page that loaded its script from a CDN. It is now a short page that links to
  `/api/openapi.json`, served with `script-src 'none'`. To browse or try the routes, load that
  document into an OpenAPI tool you run yourself. `/docs/oauth2-redirect`, which belonged to
  Swagger UI, is gone.
