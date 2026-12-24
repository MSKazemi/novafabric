# MLflow registered models

**Status: experimental.** Python API only; there is no `nova` command for it. Tested with stand-in
clients, **not against a running MLflow**. For the other MLflow functions see [MLflow](mlflow.md).

Record in a Run Capsule which version of an MLflow registered model a run used.

```python
from novafabric.interop.mlflow_registry import read_registered_model, record_registered_model

# Before the run: ask which version the alias names now.
model = read_registered_model(
    "credit-risk", alias="champion", registry_uri="http://127.0.0.1:5000"
)
print(model.version)  # load models:/credit-risk/<this version> in the run

# After the run, before the capsule is sealed. No network.
record_registered_model("path/to/capsule", model)
```

If you know the version, give `version="3"` instead of `alias`; then you can also read it after the
run. To keep the reference between two processes, save `model.model_dump_json()` and load it with
`novafabric.provenance.RegisteredModelRef.model_validate_json`.

Reading needs `mlflow` installed (`pip install mlflow`). `MLFLOW_TRACKING_URI` and
`MLFLOW_REGISTRY_URI` are not read: you name the registry.

## Aliases

An alias can be moved at any time. So it is never recorded without the version it named and the time
of that answer. An alias read after the run finished is refused, because it may have moved since:
read the model again by version. `latest` and stage names are not versions and are refused.

## What is recorded

`facets.model_provenance.registered_models` in `capsule.yaml` gets one entry per model version:

| Field | Meaning |
|---|---|
| `name`, `version` | As the registry answered |
| `alias` | The alias you asked for, if you used one |
| `resolved_at` | When the registry answered |
| `registry_source` | The registry's scheme, host and port. No user, password, path or query |
| `source_run_id`, `logged_model_id` | The MLflow run and logged model the version came from |
| `registry_status` | MLflow's state of the version, such as `READY`. Not an approval |
| `basis` | Always `declared_by_caller` |

The description, tags, stage, user and artifact location are not recorded. No weights are downloaded
and nothing is written to MLflow.

`record_registered_model` returns `False` when the capsule already has the entry. It refuses, by
raising `MlflowLinkError`, a capsule that is unfinished, sealed, or whose facet it cannot read. It
changes `capsule.yaml`, and so the capsule digest: record models **before** you seal, link or publish
the capsule.

## Checking later

`check_registered_model(model, registry_uri=...)` asks the registry again and changes nothing.

| Field | Value | Meaning |
|---|---|---|
| `version_state` | `same` | The version still has the same source run and logged model |
| | `changed` | The number now belongs to something else, for example after a delete |
| | `not_found` | The registry says there is no such version |
| | `unreadable` | No usable answer; nothing is known |
| `alias_state` | `same`, `moved` | The alias names this version, or the one in `alias_version` |
| | `unreadable` | The alias was removed, or no usable answer |
| | `not_used` | The model was not read through an alias |

## Limits

- The entry is your statement. It does not show that the run loaded or executed this model.
- MLflow gives no digest of the weights, so the entry does not identify them. If the producer
  publishes one, pin it with `novafabric.provenance.pin_fingerprint`.
- The registry is mutable. The entry says what it answered at `resolved_at`.
