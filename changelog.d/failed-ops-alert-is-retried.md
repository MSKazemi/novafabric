---
section: Fixed
---

- **A failed `ops.*` alert is no longer held back for the whole dedup window.** The window now
  starts only when an endpoint received the alert. After a failed delivery, the next emission of
  the same alert at least 60 s later (or the window, if shorter) is sent again, to the failed
  endpoints only. Endpoints that received it are not sent it twice. Nothing is queued, so an alert
  that is not emitted again is not resent.
