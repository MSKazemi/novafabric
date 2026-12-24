---
section: Fixed
---

- **The dashboard audit log names only the error type of a refused request whose error text can quote
  the request** (works today). This covers `POST /api/compliance/export/{kind}`,
  `POST /api/runs/{run_id}/scores`, `POST /api/assets`, `POST /api/assets/register-from-yaml`, and
  `POST /v0/capsules/{run_id}/scores` of the server. Before, the `error` of the entry could repeat a
  submitted value. The answer to the caller is unchanged, and so are entries already written.
