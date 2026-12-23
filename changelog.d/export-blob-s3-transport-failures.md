---
section: Fixed
---

- **`nova export-blob` reports an unreachable or malformed S3 endpoint, or missing credentials,
  without a traceback.** It prints the error and exits 1, like a rejection by the store; an
  endpoint URL without a scheme is included, and text from the error is no longer read as
  terminal markup.
