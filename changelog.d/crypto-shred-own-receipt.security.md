---
section: Security
---

- **A `crypto-shred` reads as `already_shredded` only with a receipt of the subject that the capsule names**
  (experimental). Any receipt under the capsule's name counted, so a capsule whose name was used before for another
  subject could be recorded as `applied` while its key was still there. Without such a receipt it is `skipped`
  (`pii_subject_unresolved`). Receipts of earlier releases still count.
