---
section: Fixed
---

- **A member name that is not valid UTF-8 no longer ends bundle verification with a traceback.**
  When only the entry's local header was damaged this way, `nova verify` still stopped with a
  traceback; it now reports the member as unreadable and exits `1`. When the archive cannot be
  opened for this reason, the message now shows the member's name. The assessment-cycle comparison
  (experimental, Python API) refuses such a bundle, or one of a newer ZIP version, with
  `AssessmentCycleError`.
