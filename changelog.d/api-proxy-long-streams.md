---
section: Fixed
---

- **`nova api-proxy` records a long streamed answer without a long wait.** The time to put the text together grew with
  the square of its length, so the client of an answer of several megabytes waited many seconds for the end of the
  stream. It now grows with the length only.
