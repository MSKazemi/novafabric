---
section: Fixed
---

- **`nova capsule delete` says when it cannot read a capsule** (works today). A folder that it may not open was called
  "NovaSeal-sealed", with an opt-out that does not help, and one without a `capsule.yaml` that can be read (a link to
  storage that is not mounted, a capture that stopped) "not found". Nothing was deleted, and nothing is now. The routes
  that delete a capsule no longer call a closed folder sealed either; the code stays `sealed_capsule`.
- **`nova retention` treats a capsule directory that it may not look at the same way on every Python version**: as one
  that cannot be read, which no `crypto-shred` ignores. Python 3.14 reads it as an empty one.
