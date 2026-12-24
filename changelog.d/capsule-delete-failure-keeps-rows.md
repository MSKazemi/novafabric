---
section: Fixed
---

- **A failed `nova capsule delete` keeps the capsule's index rows (works today).** A delete that
  could not finish kept the capsule but could already have removed its lineage, metadata-store
  and query-cache rows. They are now removed only as part of a delete that goes through.
  An interrupted delete (Ctrl-C) puts the capsule back, and running the command again after
  the process was killed finds the capsule and finishes the delete. Only a delete that did not
  finish and is no longer running is picked up, and a refused retry changes nothing (not on
  Windows or a filesystem without `flock`). A failed server delete also keeps the tenant's
  metadata-store rows.
