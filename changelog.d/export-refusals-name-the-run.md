---
section: Fixed
---

- **A refused export in `nova serve` names the run, not a server directory.** The HTTP 409 of the RoPA
  and examiner exports over a broken capsule seal now gives the run id and the reason; the capsule's
  path is written to the server log. When an export is refused has not changed.
