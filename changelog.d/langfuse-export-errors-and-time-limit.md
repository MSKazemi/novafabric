---
section: Fixed
---

- **The OTLP trace export (experimental) no longer quotes an unreadable capsule, and always ends.**
  The error for a manifest that is not valid YAML contained a piece of it, which could be a key or a
  prompt; it now names the file, the line and the kind of error. A receiver that sent its reply headers a byte
  at a time could hold `export_capsule` and `deliver_capsule` without limit; one attempt now takes at
  most four times `timeout_s`. If the computer has no thread or file handle left for that limit, or for
  reading the CA certificates, nothing is sent and the status is `unreachable`. A run id that
  looks like a key is redacted in `capsule_run_id` too, as it already was in the request and the receipt.
