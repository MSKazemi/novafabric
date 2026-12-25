---
section: Fixed
---

- **The dashboard contract names every 4xx answer of the policy routes** (works today). For `/api/policy/*` and
  `GET /api/seal/policy`, `api/openapi-dashboard.yaml` listed only a 422. It now also lists the 401 and 403 of these
  routes, the 400 and 413 of those that take a body, and the 409 of `POST /api/policy/sign` when `db_path` is a file that
  a capsule's seal covers, each with its body. A test provokes each of these answers and compares it with the contract.
  Nothing a route answers has changed.
