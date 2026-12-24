---
section: Added
---

- **`nova unregister` warns about dependents, and `nova lineage blast-radius` names deleted
  assets.** The warning lists the registered assets that declare the version as a dependency.
  Both messages go to stderr; exit codes and the JSON output are unchanged. An asset deleted
  before the registry kept a status history is not recognised.
