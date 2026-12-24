---
section: Security
---

- **The object store now refuses a commit chain with a missing hash link** (works today).
  `get_capsule`, `list_capsules`, rebuild and backup verification accept an unlinked commit only if
  it is version 1 or predates hash linking, and refuse a first commit that names a predecessor. A
  writer older than 0.64 that could not read the previous commit wrote such a chain: it is now
  reported as `Hash-chain link missing`. Commits are still unsigned.
