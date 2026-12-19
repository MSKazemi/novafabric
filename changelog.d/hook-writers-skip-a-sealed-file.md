---
section: Fixed
---

- **Writers that run on their own never stop your program over a sealed file.** The lifecycle
  event log (`NOVA_EVENTS_LOG`) and the OpenLineage file (`OPENLINEAGE_FILE`) log one warning and
  write nothing when a capsule's seal covers the file they are configured to write.
