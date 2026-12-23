---
section: Fixed
---

- **The install documentation for Docker Compose and Helm upgrades now works as written.** The first
  run of the source Compose stack creates the data directories before `make dev-up` (without them
  Docker created them as root and `nova` restarted with `Permission denied`) and shows how to record
  a first run that the dashboard lists (`nova capture -o /data/capsules`). The documented
  `helm upgrade` commands now pass `upgradeAcknowledged=true`, which the chart requires.
