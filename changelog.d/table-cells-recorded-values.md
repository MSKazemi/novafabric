---
section: Fixed
---
- **Tables print recorded values as they are.** In `nova eval score list`, `eval list`,
  `experiment list` and `euaiact export --pretty`, text in square brackets was read as
  styling: it disappeared from the row or ended the command in a traceback.
