---
section: Fixed
---

- **`nova server` answers 409 for a stored capsule it cannot use (works today).** When the server may not
  read the capsule's folder, reading, scoring, exporting, replaying or deleting it answered 500 or 404,
  depending on the Python version, and a child of it could be uploaded. `GET /v0/capsules/{run_id}`
  answered 500 for a `capsule.yaml` with a syntax error or a list, and 200 for an empty one. All are now a 409
  `capsule_file_unusable` with an error reference; the server log has the cause.
