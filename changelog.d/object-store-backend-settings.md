---
section: Fixed
---

- **`--backend s3`, `minio` and `ceph_rgw` work in the commands that read the object store** (works today, tested against
  an in-process S3 mock). `nova rebuild-metadata-db`, `nova backup create --profile manifest` and `nova restore` gave the
  backend no bucket and always failed. They now use `NOVA_S3_BUCKET`, `NOVA_S3_ENDPOINT_URL`, `NOVA_S3_ACCESS_KEY` and
  `NOVA_S3_SECRET_KEY`, and name a setting that is missing. `gcs` still has no bucket setting and is refused with a
  message. A rebuild from a store that cannot be listed exits 1 and writes no database.
