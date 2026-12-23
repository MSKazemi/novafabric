---
section: Changed
---

- **A passed release gate now expires.** Each publishing job refuses to publish once the gate's
  evidence is stale (24 hours after its oldest check, and never less than 3 hours after the gate
  decided), so re-running a failed job days later publishes nothing. The gate also fails when a
  second job of the same name hides a failed one, or a job reports success without having
  completed. Maintainers: recover a partial release before the deadline, or cut a new patch
  version ([release process](docs/release-process.md)).
