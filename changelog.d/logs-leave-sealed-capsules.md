---
section: Fixed
---
- Audit, replay and lineage logs are not written into a sealed capsule. The audit log and
  the dashboard audit log refuse; reading one there still works. Alert delivery auditing,
  the replay event log and the `OPENLINEAGE_FILE` sent during capture warn once and skip.
  Replay does not run when its temporary directory is inside a sealed capsule, and
  `nova lineage emit-openlineage` refuses an `OPENLINEAGE_FILE` there.
