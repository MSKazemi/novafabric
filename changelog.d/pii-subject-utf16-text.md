---
section: Security
---

- **`nova capture --pii-subject` (experimental) now treats UTF-16 text as text.** It was taken for binary and left
  in plaintext, with no `masker_errors` entry. Small files are protected in their own encoding; oversize ones are
  withheld.
