---
section: Fixed
---

- **Damaged stored bytes are no longer accepted as a capsule.** `nova export-blob` now checks an
  already-present blob before skipping it and writes a damaged one again (under `--worm` it is
  reported as unprotected, as before); it used to sign a manifest whose batch could not verify.
  `LocalWormAdapter.get()` raises `WormContentMismatchError` when the stored bytes no longer match
  their recorded sha256. The object capsule store's WAL drain no longer signs or commits a capsule
  whose uploaded object is missing or altered: the row is retried and then dead-lettered.
  `LocalWormAdapter.put()` raises `WormContentConflictError` for different bytes under an existing
  id (the stored ones are kept, as before; it used to return a receipt for the new ones), and a
  repeated put reports the first lock date. The S3 storage adapter's `get()` raises
  `WormContentMismatchError` when an object differs from its recorded sha256; objects without one
  are returned as before. The GCS storage adapter (experimental) does the same in `get()`, and its
  `put()` now asks GCS to verify a CRC32C checksum of the upload. It no longer replaces an existing object: the same bytes are a no-op, other bytes
  raise `WormContentConflictError`. The object capsule store no longer reuses a `novaseal.json` that is not a
  seal of the capsule: it raises `CapsuleIntegrityError` and commits nothing.
