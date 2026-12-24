---
section: Fixed
---

- **A rollback no longer withdraws the wrong version when another one is promoted meanwhile.** The
  current production version was chosen before the registry was locked. A version promoted in between
  stayed in production, while the rollback archived the one before it and reported success. The choice
  is now checked again under the lock; when it changed, nothing is written and the rollback says to
  retry (`nova rollback` exits 1, the dashboard route answers 409).
