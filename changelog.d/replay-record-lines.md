---
section: Fixed
---

- **`nova replay` no longer drops a record that holds a raw U+2028, U+2029 or U+0085.** It split the
  record files there and skipped the pieces without a word. It now splits on newlines only, and warns
  with the number of lines that are not a JSON record. `nova diagnose` splits the same way.
