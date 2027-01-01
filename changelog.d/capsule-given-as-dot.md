---
section: Fixed
---
- **A capsule given as `.` or `..` keeps its name.** `nova export-rocrate .` wrote
  `.rocrate.zip` inside the capsule, not `<capsule>.rocrate.zip` beside it, and other
  commands built file names and record ids from the empty name.
