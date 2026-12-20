---
section: Fixed
---

- **The push gate tests what is pushed.** The pre-push hook now refuses a commit that is not checked
  out, or uncommitted changes, and a change to a file's executable bit no longer reuses an earlier pass.
