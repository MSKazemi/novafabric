---
section: Fixed
---

- **An exception thrown into an async generator under `@agent` is no longer the context of the next
  one.** An error the generator raised after it had handled a thrown-in exception (`athrow`) showed
  that exception as its `__context__`, which it does not without the decorator.
