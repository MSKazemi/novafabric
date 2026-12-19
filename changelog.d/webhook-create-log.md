---
section: Security
---

- **The log line for a new webhook names only the host of its URL.** `nova server` logged the whole
  URL at INFO level when a webhook was created, including any user name, password, path or query
  in it. It now logs the scheme, host and port. If your webhook URLs carry credentials, check
  logs collected at INFO level and rotate any that appear there.
