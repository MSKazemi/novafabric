---
section: Fixed
---

- A safety case no longer marks a completeness claim `SUPPORTED` when the capsule itself
  says records may be missing: no capture hook known to have been active, a manifest call
  count the stream does not reach, a stream whose emitter never started, a pod capsule that
  did not come back whole, or an OpenTelemetry import. The claim is `CONTESTED` and the
  reason names the sign. `nova evidence completeness --coverage`, also with `--mlflow-run`,
  now reads the hook state that framework adapters record under `tags`. Tests added,
  not run.
- `nova evidence completeness --coverage --mlflow-run` gives no verdict on the call counts of a capsule whose pod copy did
  not come back whole (new limit `pod_sync_incomplete`), and `nova serve` holds the capsule
  streams to its read limits before it builds a safety case that reads them.
