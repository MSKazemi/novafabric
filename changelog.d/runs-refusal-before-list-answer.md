---
section: Fixed
---

- **A refused Runs live stream is no longer undone by a list answer that arrives after it.** When the
  stream's ticket request was refused (HTTP 403) while the first list load was still in flight, the late
  list answer put the runs back and left the "Access refused" text beside them, with no Retry button.
  The refusal now stands, whichever answer arrives first, until you retry or a later load succeeds.
