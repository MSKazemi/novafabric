---
section: Security
---

- **A private key body is masked when its `BEGIN` line is missing and other text stands before it**
  (works today), as in an error message that quotes part of a key. This covers support bundles and
  the `nova serve` log. It is best effort. Files and log lines already written do not change.
