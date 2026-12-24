---
section: Fixed
---

- **A release can no longer ship a web dashboard or topology viewer older than its source** (works today). Both
  bundles are committed build output; a test now fails when one was not built from the committed sources,
  lock file and configuration. The viewer's bundle has a new file, `build-inputs.sha256`, for this check.
