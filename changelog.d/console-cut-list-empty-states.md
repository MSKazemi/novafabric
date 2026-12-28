---
section: Fixed
---

- **GDPR Subject Proof and the signed promotion policies say when an empty list is partial.** If such
  a list is marked as cut and has no row, the console shows a "Partial" notice instead of saying that
  there is nothing. This is defensive: the server marks these two lists as cut only when it still sends
  rows.
