---
section: Fixed
---

- **`nova verify` fails an Evidence Bundle whose unsigned manifest entries were edited** (works today).
  The members statement cannot sign its own entries in `artifacts[]`, `attestations[]` and
  `signatures[]`, so they are now recomputed or compared with the signed entries of the same key, and
  any other value, added field or second entry is refused. The API, the MCP evidence server and the
  browser verifier do the same. Its `signed_at` must be a UTC time, but which time stays unsigned and is
  never shown. A manifest path that is a list or an object is now a failed check, not a crash.
