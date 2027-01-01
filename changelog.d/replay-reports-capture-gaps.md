---
section: Changed
---
- `nova replay --mode forensic` and `--mode mocked` now warn when the capsule says model or tool
  calls may not have been captured (`env_warnings` field `capture_gaps`). Neither mode refuses or
  changes its status for it.
