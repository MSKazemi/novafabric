---
section: Fixed
---

- **The dashboard's audit bundle now refuses what `nova audit bundle` refuses.** A capsule
  whose seal fails verification is no longer bundled, files no seal covers are left out, and
  linked files are not followed.
