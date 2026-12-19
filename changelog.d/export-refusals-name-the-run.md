---
section: Fixed
---

- **A refused export in `nova serve` names the run, not a server directory.** The HTTP 409 of the RoPA
  and examiner exports over a broken capsule seal now gives the run id and the reason; the capsule's
  path is written to the server log. The RO-Crate and evidence cart refusals that included the path
  name the capsule the same way. When an export is refused has not changed.
