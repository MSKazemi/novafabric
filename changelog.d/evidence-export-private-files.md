---
section: Security
---

- **Rewriting an evidence bundle and staging an export no longer rely on names or folders others
  control** (experimental). `nova export-evidence --timestamp` wrote its new copy under a fixed
  name; it now uses a new private file with a random name and never follows a link. The
  `.export-staging/` folder is made readable by its owner only, is refused when it belongs to another
  user and is not private, and an export whose staging copy cannot be locked stops with
  `ExportStagingError` instead of going on. `nova export-evidence` then stages in the system's
  temporary folder and says so.
