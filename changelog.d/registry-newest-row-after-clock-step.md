---
section: Fixed
---

- **Label moves, label protection and eval results take effect when the clock steps back.** A new
  row dated before the one it replaces was reported as applied but ignored: a label did not move, a
  label stayed unprotected, and an older passing eval cleared the promotion gate over a newer
  failure. A new row is now never dated before the one it replaces.
