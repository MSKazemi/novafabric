---
section: Fixed
---

- **A value that is not a finite number never counts toward a pass in the promote gate or a
  safety case.** A recorded eval score of that kind counts as `0.0`, and a safety-case claim
  that depends on such a value is `CONTESTED` or `UNKNOWN`. A result with no score keeps its
  pass/fail meaning. Exit codes and JSON shapes are unchanged.
