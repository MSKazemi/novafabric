---
section: Fixed
---
- **`nova scan-secrets` prints the values of a finding as they are.** Bracketed text from
  `redaction-proof.json` was read as styling in the table: it disappeared from the row, or
  ended the command in a traceback.
