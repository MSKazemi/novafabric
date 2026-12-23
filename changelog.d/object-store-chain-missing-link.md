---
section: Security
---

- **The object store now refuses a commit chain with a missing hash link** (works today).
  `get_capsule`, `list_capsules`, rebuild and backup verification used to skip the link check for any
  commit whose `prev_commit_hash` was `null`, so a removed or reordered commit could pass. They now
  accept an unlinked commit only if it is version 1 or predates hash linking (its JSON has no
  `prev_commit_hash` key, and neither does any commit before it), and refuse a first commit that
  names a predecessor. A writer older than 0.64 that could not read the previous commit wrote a
  `null` link; such a chain is now reported as `Hash-chain link missing`. Commits are still unsigned,
  so a deliberate rewrite that drops the key everywhere or recomputes the hashes is not detected.
