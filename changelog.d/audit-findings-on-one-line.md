---
section: Fixed
---

- **`nova audit map` and `nova audit report` print each finding on one line.** On a narrow terminal, or
  through a pipe, the line was broken at the width of the terminal, so a search for a capsule id could
  miss it.
