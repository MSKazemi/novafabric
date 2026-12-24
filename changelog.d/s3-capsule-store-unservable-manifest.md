---
section: Fixed
---

- **The experimental S3 capsule store refuses a capsule it could not serve later.** A sealed capsule
  whose `capsule.yaml` is over 16 MiB was stored with `201`, and then every get answered
  `500 capsule_integrity_failed`. The upload is now `400` and nothing is written to the bucket.
