---
section: Fixed
---

- **Usage recorded just after its month was closed is no longer lost.** Such a write (it waited for
  the database across midnight, or came from a server whose clock is behind) went to a counter that
  no report or quota reads. It is now booked in the first open month. Closed months do not change.
