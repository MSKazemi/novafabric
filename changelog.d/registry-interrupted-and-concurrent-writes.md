---
section: Fixed
---

- **The asset registry no longer overwrites a concurrent status change.** A promotion or rollback
  that raced another process could bring back an archived version, or leave an asset with no
  production version. It now writes nothing and asks you to retry.
- **An interrupted registry upgrade is now retried.** If creating the status history failed partway
  (for example on a locked database), the current production versions were never recorded. The
  table and its rows are now written together. A registry already left that way is not repaired.
