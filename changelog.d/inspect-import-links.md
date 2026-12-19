---
section: Security
---

- **The Inspect importers no longer write through a link inside a capsule.** `nova eval
  import-inspect` could write its import record outside the capsule through a planted symlink. Both
  importers now refuse a capsule that holds a symlink, or a capsule path that is one, before writing
  anything.
