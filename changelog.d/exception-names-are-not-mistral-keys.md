---
section: Fixed
---

- **A 32-letter exception class name in plain text is no longer redacted as a Mistral key** (works
  today). A name such as `ReplayToolRecordNotServableError` in a captured traceback became
  `[REDACTED:mistral-api-key]`. A CamelCase, letters-only token that ends in `Error`, `Exception` or
  `Warning` is now left; every other 32-character token is redacted as before.
