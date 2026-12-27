---
section: Fixed
---

- **Annex IV elements are no longer `complete` from evidence that does not answer them.** A plain
  capture showed 9 of 15 elements `complete`: the test reports (15) on a secret-scan file alone,
  post-market monitoring (9) on a count of zero model calls. Only fields about an element's own
  subject count now, an empty file or a count of zero is no evidence, and an element with none is
  `missing`, not `partial`. From a capsule alone only element 13, the run record, can be `complete`.
  Element 6, changes over the lifetime, is now `operator_declared`. Expect lower counts.
- **`nova export-nis2` no longer reports the capsule's `created_at` as the first detection of the
  incident.** `first_detection_timestamp` is `missing` unless you pass the new `--detected-at`
  (ISO 8601 with a UTC offset); it is then written in UTC and marked `operator_asserted`. Add the
  option to scripts that write these reports. `GET /api/compliance/nis2` takes no detection time, so
  its reports have the field `missing`.
