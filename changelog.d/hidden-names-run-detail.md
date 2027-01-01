---
section: Security
---

- **Below `admin`, the run detail no longer names hidden input and output files**
  *(experimental)*. `GET /api/runs/{run_id}` writes such a name in `inputs` and `outputs` as
  `(hidden file N)` and keeps the size. What the run itself recorded is returned as captured, and an
  `admin` token gets what it got.
