---
section: Fixed
---
- **Tables print recorded values as they are.** In `nova eval score list`, `eval list`,
  `eval run`, `experiment list`, `euaiact export --pretty` and `mcp risk-report`, text in
  square brackets was read as styling: it disappeared from the row or ended the command in
  a traceback.
