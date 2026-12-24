---
section: Fixed
---

- **Ray Core capture (experimental) no longer fails a task when capture cannot start**, for
  example when the working directory was removed. The task runs uncaptured and the failure is counted.
- Framework adapters no longer replace your exception with another one when its message cannot be read.
