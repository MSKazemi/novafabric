---
section: Fixed
---

- **`record.wrap_retriever` no longer records an async retrieval as completed before it has run**
  (experimental). A coroutine is now recorded when it is awaited, as completed or failed, with the
  count of its result.
