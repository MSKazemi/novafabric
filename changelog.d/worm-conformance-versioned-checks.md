---
section: Fixed
---

- **`nova-worm-test` now tests the locked object version.** Delete and overwrite checks sent no
  version ID, which a versioned Object Lock bucket accepts, so compliant backends failed them. The
  two legal-hold checks could pass on a backend that ignores legal hold. The lifecycle check
  replaced the bucket's lifecycle rules and left its own behind; it now restores them. Re-run
  earlier reports. On a bucket with default retention the legal-hold checks now fail.
