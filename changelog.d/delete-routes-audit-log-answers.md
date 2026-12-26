---
section: Fixed
---

- The capsule delete routes of `nova serve` and `nova server` (experimental) answer 503 before doing
  anything when the dashboard audit log cannot be opened. When a capsule was deleted and its audit
  entry could not be written, the answer now also names what the delete left.
