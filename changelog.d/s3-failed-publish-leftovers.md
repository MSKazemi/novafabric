---
section: Changed
---
- With `capsule_store.backend: s3`, a capsule too large for one commit object is now refused with
  `400` before any file is uploaded, and a publish that fails logs
  `capsule_store_publish_failed` with the folder whose files may be left in the bucket. The
  server still deletes no stored object.
