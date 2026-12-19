---
section: Fixed
---

- **`nova export-blob` refuses a `file:` destination inside a sealed capsule cleanly.** It now exits
  `2` with an "Export refused" message, where it ended in a traceback with exit `1`. With `--worm` it
  also no longer changes the permissions of member blobs already in that directory before refusing.
