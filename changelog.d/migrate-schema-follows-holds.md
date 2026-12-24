---
section: Security
---

- **`nova migrate-schema` follows legal holds and WORM locks** (experimental). A capsule that needs
  migrating is reported as failed and left as it is while a legal hold is active in any registry, a
  WORM lock is on the run, or one of the two cannot be read, also with `--backup`. A dry run lists it
  as skipped.
