---
section: Fixed
---
- **Lineage hot index:** `LineageStore.build_hot_index()` no longer reports a cut-off upstream set as
  complete. A node that lost edges to the size bound stays incomplete when a later edge names it, so
  the query is a miss and the caller reads the store.
