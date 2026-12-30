---
section: Fixed
---

- A `record.tool` call whose arguments are completed by a decorator under it was not recorded, so
  a call denied by `hold=` left no trace. It is now recorded, and marked not servable by replay
  because what the function was really given is not known.
