---
section: Security
---

- **Below `admin`, the trust radar, the assurance report and the alert feed no longer name hidden
  files, and the alert feed shortens the failed capsule's directory** *(experimental)*.
  `GET /api/runs/{run_id}/trust-radar`, `GET /api/assure/{run_id}` and `GET /api/alerts/recent`
  write a hidden file as `(hidden file N)`, as the other verification routes do. An `admin` token
  gets what it got.
