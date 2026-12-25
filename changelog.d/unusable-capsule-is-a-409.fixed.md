---
section: Fixed
---

- **`nova server` answers 409 for a stored capsule it cannot use (works today).** When the server may not
  read the capsule's folder, reading, scoring, exporting, replaying or deleting it answered 500 or 404,
  depending on the Python version, and a child of it could be uploaded. `GET /v0/capsules/{run_id}`
  answered 500 for a `capsule.yaml` with a syntax error or a list, and 200 for an empty one. All are now a 409
  `capsule_file_unusable` with an error reference; the server log has the cause. `POST /v0/capsules/bulk-delete`
  reports such a capsule as an `error` item and goes on with the others; on Python 3.12 it answered 500 and lost the
  results of the capsules it had already deleted. When the server may not enter the capsule store itself, these
  requests answer 503 `capsule_store_unavailable`, and a bulk delete reports that code for each run.
