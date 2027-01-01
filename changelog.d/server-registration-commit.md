---
section: Fixed
---

- **`nova server` no longer records the commit of its own working directory for an asset
  registered over HTTP** *(experimental)*. `git_commit_sha` is now null there; it said nothing
  about the caller's spec.
