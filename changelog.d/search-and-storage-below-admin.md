---
section: Security
---

- **Dashboard scopes below `admin` get less from search and storage validation** *(experimental)*.
  The content search no longer indexes the recorded reason why a capsule was left unsealed, for any
  scope, `admin` and `nova search` included. Below `admin`, `scope=all` shortens server paths as the
  other listings do. Existing indexes are read again the next time `nova serve` starts or `nova
  search --reindex` runs. `GET /api/storage/validate` now needs `admin` for a bucket other than
  `nova-capsules` or `NOVA_S3_BUCKET`.
