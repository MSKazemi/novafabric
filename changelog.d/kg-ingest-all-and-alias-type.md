---
section: Fixed
---

- **`nova kg ingest --all` no longer ignores a conflicting argument.** With `--source nats` or a
  capsule directory it ran a bulk ingest instead. It now exits 2.
- **`POST /api/kg/aliases` rejects an unknown `entity_type`,** as `nova kg alias register` does. No
  lookup asks for another type, so the alias was stored and never found. The answer is
  `ok: false` with the accepted values.
