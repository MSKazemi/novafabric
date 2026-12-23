---
section: Security
---

- **`nova backup create` no longer writes a password from the seal log location into the set
  (works today).** A `NOVAFABRIC_SEAL_DB_PATH` or `merkle_db` that was not recognised as a
  Postgres DSN (a leading space, another driver or letter case, a `password=…` string, quotes
  around it) was copied into `manifest.json` and printed. The value is now stripped as capture
  strips it, and shown only when it is a plain file path. Other messages that name the location
  also mask `password=…`. A value with `://` that does not start with a supported scheme, such
  as a quoted DSN, is now refused instead of being opened as a file. Check manifests of earlier
  sets and rotate a password that appears in one.
