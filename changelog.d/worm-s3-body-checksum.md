---
section: Fixed
---

- **The object capsule store (experimental) can write to an S3 service that checks checksums.** Its S3
  adapter, also used for MinIO and Ceph RGW, sent the content address as `x-amz-checksum-sha256`. That
  digest also covers a header, so a service that checks it, as S3 does, answered `BadDigest`.
  The adapter now sends the SHA-256 of the body. Keys, content addresses and stored objects are
  unchanged.
