---
section: Fixed
---

- **`nova server start --workers N` starts on a busy or CPU-limited host.** A worker that did not
  answer within 5 seconds, its own start included, was killed and replaced, for ever. It now has 60 seconds.
