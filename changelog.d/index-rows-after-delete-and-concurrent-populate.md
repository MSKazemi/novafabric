---
section: Fixed
---

- **A run deleted or purged while it was being indexed no longer comes back in the derived stores.**
  An indexer that had already read the capsule could write its runs-list row, its searchable text or
  its `nova query` cache rows after the delete had removed them. Each write now checks, while it holds
  the database write lock, that the capsule directory is still there.
- **Two `nova annotate queue populate` runs at the same time no longer enqueue a subject twice.**
