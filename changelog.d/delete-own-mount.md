---
section: Fixed
---

- **Capsule deletes work when the capsule directory is its own mount** (for example the release
  Compose file, with a read-only root). The capsule is moved to `<capsule-dir>/.deleting/`
  there; before, the delete failed. `.deleting` is no longer accepted as a run id.
