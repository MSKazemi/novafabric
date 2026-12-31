---
section: Fixed
---

- A safety case no longer marks a completeness claim `SUPPORTED` when the capsule itself
  says records may be missing: no capture hook known to have been active, a manifest call
  count the stream does not reach, a stream whose emitter never started, a pod capsule that
  did not come back whole, or an OpenTelemetry import. The claim is `CONTESTED` and the
  reason names the sign. `nova evidence completeness --coverage` and `nova compare mlflow`
  now also read the hook state that framework adapters record under `tags`. Tests added,
  not run.
