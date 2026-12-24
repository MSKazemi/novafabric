---
section: Fixed
---

- **`nova server start` no longer refuses TLS paths that are `null`** (works today). `cert_path:` and
  `key_path:` without a value, as a template can write them, ask for no TLS and now count as not
  set.
