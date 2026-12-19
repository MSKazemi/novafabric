---
section: Fixed
---

- **The S3 Object Lock check calls the right operation.** `nova storage validate` and
  `GET /api/storage/validate` called a method that boto3 does not have, so they failed with
  `AttributeError` before reading the bucket. They now use `GetObjectLockConfiguration`.
