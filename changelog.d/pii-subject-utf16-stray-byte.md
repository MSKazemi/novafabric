---
section: Security
---

- **`nova capture --pii-subject` (experimental) now protects UTF-16 text that ends in a stray
  byte** (for example a newline appended by a shell). It was taken for binary and left as it was.
