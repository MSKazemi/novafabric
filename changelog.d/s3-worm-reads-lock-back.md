---
section: Changed
---

- **S3 WORM writes report an Object Lock only after reading it back.** After each write the S3 adapters
  read the retention of that version and report a lock only when the store confirms a `COMPLIANCE`
  lock lasting at least as long as requested. The bucket must have Object Lock and versioning: a put that
  returns no version id fails. A write the store does not confirm fails; an unlocked
  version it names is removed by version id, and the error says whether that removal worked.
  `nova export-blob --worm` applies the same rule to blobs already at the destination, and reports
  an unconfirmed lock as a resumable export failure. The identity that writes must be allowed
  `s3:GetObjectRetention`, and `s3:DeleteObjectVersion` for that removal. See
  [server deployment](docs/ops/server-deployment.md) for the IAM actions. A batch export with an unlocked blob now writes its manifest
  without a lock request, matching the `worm: null` it records.
