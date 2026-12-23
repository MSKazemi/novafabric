---
section: Fixed
---

- **The collector spool (experimental) no longer loses events in three crash and restart cases.**
  A dead-letter line cut short by a full disk or a crash no longer swallows the next event. A
  spool reopened after a commit part way through a multi-line segment resumes there, and eviction
  keeps that segment. A completed temp segment recovered after the checkpoint had passed its
  number is renumbered and forwarded instead of deleted; it may be delivered twice.
