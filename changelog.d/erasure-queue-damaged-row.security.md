---
section: Security
---

- **A damaged row of the erasure queue is in the state `UNKNOWN`, not absent and not completed** (experimental). `nova
  restore` passed without a word when the state of a completed erasure in `erasure.db`, or the type of its subject, was
  damaged or was no longer the one of its receipt, although the set had brought the erased key back. It now destroys the
  erased keys that it can prove, and fails the `erasure-record-check` step for the row. An erasure request for a
  subject without a key ended `COMPLETED` on a receipt that did not match its hash, and `subject_not_found` when the older
  request could not be read. It is now `FAILED`, with a text that says which record cannot be read, and the route answers
  422 for it, and for a damaged key, instead of 500.
- **One damaged row no longer stops the erasure queue** (experimental). `nova pii erasure-queue list` and `GET
  /api/compliance/erasure/status` show the other requests and the damaged one as `UNKNOWN`, with the new field `unreadable`;
  the command still exits 1, and the route answers 200 where it answered 422 or 500. A stored text is no longer in the
  error. A damaged open request no longer stops a new erasure of the same subject. The route reads the queue in a thread, so a
  long queue does not hold up other requests to `nova serve`.
  [What to do about the row](docs/ops/backup-restore.md#an-erasure-request-that-cannot-be-read).
