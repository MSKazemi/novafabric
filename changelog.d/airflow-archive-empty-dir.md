---
section: Added
---

- **A Kubernetes `emptyDir` on disk is not counted as `ARCHIVED` (experimental).** The archive state
  of `NovaCaptureOperator` in `integrations/airflow/` reads `UNKNOWN` there. The operator also takes
  `archive_file_systems`, such as `["nfs4"]`, to count a capsule as kept only on file system types
  you name; use it where a worker's own disk is lost with the machine, which cannot be detected.
  Neither changes capture or the command's result.
