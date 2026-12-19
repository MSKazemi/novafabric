---
section: Fixed
---

- **More commands now leave a sealed capsule as it is.** `nova mcp-proxy` and `nova api-proxy` refuse
  to record into a sealed capsule, and the Python capsule writer refuses to reopen one.
  `nova server scim-map-group --config`, `nova migrate-to-postgres --log` and the AI-BOM and migration
  library functions no longer write over a file the seal covers. `nova collector rebuild --target`,
  `nova diagnose --replay-dir` and `nova import --capsule-dir` refuse a directory inside a sealed
  capsule. Each writes nothing when it refuses.
