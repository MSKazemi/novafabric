---
section: Fixed
---

- **Capsule deletes work when the capsule directory is its own mount** (for example the release
  Compose file, with a read-only root). The capsule is moved to
  `<capsule-dir>/.novafabric/deleting/` there; before, the delete failed. Backups and scans skip
  that directory, and uploads and imports refuse the names `.novafabric` and `.deleting`.
