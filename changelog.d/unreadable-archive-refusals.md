---
section: Security
---

- **Evidence Bundle verification and the Inspect `.eval` import refuse more altered or damaged
  archives.** `nova verify`, `nova serve` and the browser verifier now refuse a bundle that marks
  a member as something other than a regular file. `nova verify` and the import give a message,
  not a traceback, for an index that places a member outside the file, and for member names or
  compressed data they cannot read. A `manifest.json` nested more than 200 levels deep is refused.
  `nova verify` prints member names as the archive states them, with control characters spelled
  as escapes.
