---
section: Fixed
---

- **A refused export, redaction, deletion, registration or dashboard save is never announced as done.**
  When the server answered such an action with `ok: false` in an otherwise successful response, the
  dashboard showed a success message. It now shows the server's reason as an error.
- **All edge colours of the lineage graph stand out in the light theme.** `derived_from` and
  `attested_by` lines were under 3:1 on the graph's dark canvas.
- **The system health report says "1 asset" and "1 edge"** instead of "1 assets" and "1 edges".
