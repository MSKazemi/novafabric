---
section: Fixed
---

- **`nova session replay --mode semantic` no longer reports a turn as `reproduced` when nothing
  was compared.** **Behaviour change:** a turn with fewer than two recorded responses is `skipped`,
  the session is `partial` unless another turn refused or diverged (exit 1), and `notes` says why.
- The re-performance note of a failed semantic replay no longer says the replay completed, and an
  incomplete semantic comparison in which no text was compared now says so.
