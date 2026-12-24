---
section: Fixed
---

- **`nova trend --metric cost` says when a capsule's cost is partial.** If only some of a capsule's
  calls had a recorded cost, the report summed those and gave no warning. It now counts the calls
  without a cost in `warnings`. No value changes.
