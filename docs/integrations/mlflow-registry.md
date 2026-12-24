# MLflow registered models

**Status: experimental.** Python API only; there is no `nova` command for it. Tested with stand-in
clients. The [live check](../../integrations/mlflow/README.md) has a registry step, but it has **not
been run against a real MLflow yet**. For the other MLflow functions see [MLflow](mlflow.md).

State which version of an MLflow registered model a run used, in one of two ways:

| | [Record it in the capsule](#recording-in-the-capsule) | [Sign a statement beside it](#signing-a-statement) |
|---|---|---|
| Capsule | Must not be sealed yet; `capsule.yaml` changes | Sealed or not; not changed |
| Alias | Kept, with the version it named | Refused; give the version |
| Signed | Only by sealing the capsule afterwards | Yes, with your key |

If you do both, record first, then seal, then sign: recording changes the capsule digest.

## Recording in the capsule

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
| | `changed` | The number now belongs to something else: the model was deleted and made again |
| | `not_found` | The registry says there is no such version |
| | `unreadable` | No usable answer; nothing is known |
| `alias_state` | `same`, `moved` | The alias names this version, or the one in `alias_version` |
| | `unreadable` | The alias was removed, or no usable answer |
| | `not_used` | The model was not read through an alias |

## Signing a statement

`attest_model_version` reads one numbered version from the registry and signs, with your ed25519
key, an in-toto statement about a finished capsule's digest. You get a DSSE envelope to keep
**outside** the capsule.

```python
import json
from pathlib import Path

from novafabric.evidence.signing import LocalSigner
from novafabric.interop.mlflow_registry_attest import (
    attest_model_version,
    verify_model_version_attestation,
)

capsule = "path/to/capsule"
envelope = attest_model_version(
    capsule,
    "credit-risk",
    "3",
    signer=LocalSigner(Path("path/to/private.pem")),
    registry_uri="http://127.0.0.1:5000",
)
Path("model-version.dsse.json").write_text(json.dumps(envelope))

# Later, offline, with a public key you already trust.
predicate = verify_model_version_attestation(
    envelope, capsule, Path("path/to/public.pem").read_bytes()
)
```

The statement holds the same registry fields as above, the capsule run id and seal status, the time
of the read, `weightsDigestVerified: false` and its own list of limits. Verification fails if the
signature does not match your key or the capsule digest has changed. As for the
[back-link](mlflow.md#linking-a-run), `scores.jsonl` and `comments.jsonl` are not part of the digest.

## Limits

For both ways:

- It is your statement. It does not show that the run loaded or executed this model.
- MLflow gives no digest of the weights, so they are not identified. If the producer
  publishes one, pin it with `novafabric.provenance.pin_fingerprint`.
- The registry is mutable. You get what it answered when it was read, not that
  it held the same when the run happened, nor that whoever can write to it is honest.
- No approval, stage or promotion is implied.
