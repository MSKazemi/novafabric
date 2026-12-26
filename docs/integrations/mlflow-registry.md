# MLflow registered models

**Status: experimental.** Python API only; there is no `nova` command for it. Tested with stand-in
clients, and on 2026-12-24 from the source tree against one MLflow 3.19.0 server with the registry
step of the [live check](../../integrations/mlflow/README.md). For the other MLflow functions see [MLflow](mlflow.md).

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
`MLFLOW_REGISTRY_URI` are not read: you name the registry. These are refused, so that the record
names the registry that answered:

- an address that redirects: give the final one
- a Databricks registry URI, or a client of one: MLflow can send those requests with the Databricks
  SDK, which may follow redirects whatever NovaFabric sets
- a `client` together with another `registry_uri` than the client's own
- an address with a query, or with a path that looks like a secret
- a SQLite file that does not exist, which MLflow would create

One address can serve several MLflow workspaces. `MLFLOW_WORKSPACE` or `mlflow.set_workspace` still
chooses one, and it is recorded. An MLflow that does not say which workspace it read is refused
while `MLFLOW_WORKSPACE` is set.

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
| `registry_source` | The registry's scheme, host, port and path, without user and password. For a database only its kind, such as `sqlite:` |
| `registry_workspace` | The MLflow workspace, if not the default one |
| `version_created_at` | When the registry says the version was made |
| `source_run_id`, `logged_model_id` | The MLflow run and logged model the version came from |
| `registry_status` | MLflow's state of the version, such as `READY`. Not an approval |
| `basis` | Always `declared_by_caller` |

The description, tags, stage, user and artifact location are not recorded. No weights are downloaded
and nothing is written to MLflow.

`record_registered_model` returns `False` when the capsule already has the entry. A version made
again under the same number is another entry. It refuses, by raising `MlflowLinkError`, a capsule
that is unfinished, sealed, or whose facet it cannot read. It changes `capsule.yaml`, and so the
capsule digest: record models **before** you seal, link or publish the capsule.

A capsule that a legal hold or a WORM lock covers is refused too (experimental), as
[the commands that rewrite `capsule.yaml`](../cli-reference.md#commands-that-rewrite-capsuleyaml)
refuse it. Each record is one `capsule.rewrite` entry in the audit log. When the log cannot take the
entry, nothing is changed. When it fails after the change, the error says that the model was recorded
and holds the entry: keep it.

## Checking later

`check_registered_model(model, registry_uri=...)` asks the registry again and changes nothing.

| Field | Value | Meaning |
|---|---|---|
| `version_state` | `same` | The version still has the same creation time, source run and logged model |
| | `changed` | One of them differs: the model was deleted and made again |
| | `not_found` | The registry says there is no such version |
| | `unreadable` | Another registry than the recorded one (not asked), an address that names no single registry, no usable answer, no creation time, or neither a source run nor a logged model to compare; nothing is known |
| `alias_state` | `same`, `moved` | The alias names this version, or the one in `alias_version` |
| | `unreadable` | The alias was removed, no usable answer, or the registry cannot be told apart as above |
| | `not_used` | The model was not read through an alias |

`same` needs an `http` or `https` address, written as when the model was read. For a database
(`sqlite:`) or a local path only the kind of registry is recorded, so a copy could not
be told from the original: `same` is never answered there. A difference is still reported.

## Completeness grade

`grade_registered_model(model)` says how much of the version's origin a reference holds. It reads
only the reference, so it works offline, also on one loaded from a capsule with
`novafabric.provenance.facet_from_capsule`.

| `grade` | The reference holds |
|---|---|
| `source_linked` | The registry, the version's creation time, and a source run or a logged model |
| `version_only` | Less than that |

`missing` lists what is absent: any of `registry_source`, `version_created_at`, `source_run_id` and
`logged_model_id`, and always `weights_digest` and `execution_evidence`, which MLflow does not give.
No grade means that the model was verified or that the run used it. A weight fingerprint pinned in
the capsule is not tied to one registered model and does not change the grade.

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
of the read, `weightsDigestVerified: false`, the [completeness grade](#completeness-grade) as
`provenanceCompleteness` (statements signed before it was added have none) and its own list of
limits. Verification fails if the signature does not match your key, the capsule digest has changed,
or the statement is not one that `attest_model_version` would make, for example one that calls the
weights verified, has a grade other than the two above, or has a `missing` list that leaves out
`weights_digest` or `execution_evidence`. It does not compute the grade again from the registry
fields, and it does not check *which* registry was read: compare `predicate["registry"]` with the one
you expect. Nothing is signed for a version whose state is not `READY`, or for a `client` that does
not say which registry it reads. As for the
[back-link](mlflow.md#linking-a-run), `scores.jsonl` and `comments.jsonl` are not part of the digest.

## Limits

For both ways:

- It is your statement. It does not show that the run loaded or executed this model.
- MLflow gives no digest of the weights, so they are not identified. If the producer
  publishes one, pin it with `novafabric.provenance.pin_fingerprint`.
- The registry is mutable. You get what it answered when it was read, not that
  it held the same when the run happened, nor that whoever can write to it is honest.
- No approval, stage or promotion is implied. To see the statement next to the
  evaluation, human review and approver, use the
  [promotion dossier](../cli-reference.md#nova-seal-verify-capsule-id---offline).
