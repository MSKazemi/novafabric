---
section: Fixed
---

- **Annex IV elements are no longer `complete` from evidence that does not answer them.** A plain
  capture showed 9 of 15 elements `complete`: the test reports (15) on a secret-scan file alone,
  post-market monitoring (9) on a count of zero model calls. Only fields about an element's own
  subject count now, an empty file or a count of zero is no evidence, and an element with none is
  `missing`, not `partial`. From a capsule alone only element 13, the run record, can be `complete`.
  Element 6, changes over the lifetime, is now `operator_declared`. Expect lower counts.
- **Annex IV reads the evaluation and oversight records a capsule holds.** Scores in `scores.jsonl`
  count for elements 4, 9 and 15, and records in `human_approvals.jsonl` and the tool-permission
  event files for element 11, as `partial` at best. They are `capsule_verified` only when
  `capsule.yaml` lists the file's digest; otherwise `unverifiable`. Records added after sealing,
  including scores kept in the score store, are not counted. `GET /api/compliance/annex-iv` now holds
  these files to the server's read limit.
- **`nova export-nis2` no longer reports the capsule's `created_at` as the first detection of the
  incident.** `first_detection_timestamp` is `missing` unless you pass the new `--detected-at`
  (ISO 8601 with a UTC offset); it is then written in UTC and marked `operator_asserted`. Add the
  option to scripts that write these reports. `GET /api/compliance/nis2` takes no detection time, so
  its reports have the field `missing`. Python callers of `NIS2Exporter.build_nis2_report` that pass
  `first_detection_timestamp` without a UTC offset, or not in ISO 8601, now get `ValueError`.
