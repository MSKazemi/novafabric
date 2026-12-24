---
section: Fixed
---

- **A captured async call that is dropped before it finishes no longer prints
  `Exception ignored in: <coroutine>` with `ValueError: ... created in a different Context`**
  (works today). This happened when Python's garbage collector closed the unfinished coroutine.
