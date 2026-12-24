---
section: Security
---

- **Credential checks are consistent in three places.** `nova server` now refuses an API key owned by
  `svc:<name>` once that service account is disabled, as it already did for the account's tokens.
  In `nova serve`, `POST /api/evidence/{run_id}` with a `key_path` now needs `admin` (without one,
  `operate` still exports with the default key), and an Evidence Bundle download ticket ends with
  the browser session that asked for it. **Upgrade step:** a script that names `key_path` with an
  `operate` token needs an `admin` token, or must leave `key_path` out.
