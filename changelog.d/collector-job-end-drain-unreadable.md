---
section: Fixed
---

- **The job-end spool drain (experimental) no longer reports success with unsent events.**
  `novafabric-spool-forwarder --drain-until-empty` exits `3`, not `0`, when the spool holds
  `*.unreadable` segments, whose events were never sent.
