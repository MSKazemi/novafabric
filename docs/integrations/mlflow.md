# MLflow run back-link

**Status: experimental.** Python API only; there is no `nova` command for it.

Given an MLflow run, find the local evidence for it. `link_run` records which Run Capsule belongs
to which MLflow run, and can optionally write that reference onto the run as two tags.
For jobs that had no tracking server while they ran, see
[publishing offline runs later](#publishing-offline-runs-later).

```python
from novafabric.interop.mlflow_link import link_run, write_receipt

capsule = "path/to/capsule"

# Offline: no MLflow package, no network.
receipt = link_run(capsule, "<mlflow-run-id>")

# Reads the run and reports what would happen. Writes nothing.
receipt = link_run(capsule, "<mlflow-run-id>", tracking_uri="http://127.0.0.1:5000")

# Writes the tags, then reads them back.
receipt = link_run(
    capsule, "<mlflow-run-id>", tracking_uri="http://127.0.0.1:5000", dry_run=False
)
write_receipt(receipt, "link-receipt.json", capsule_dir=capsule)
```

Publishing needs `mlflow` installed (`pip install mlflow`); NovaFabric does not depend on it.
`MLFLOW_TRACKING_URI` is not read: you name the destination.

## What leaves the machine

For `link_run`, only two tags: `novafabric.capsule.digest` and `novafabric.capsule.run_id`. No capsule files,
prompts, outputs, paths or signatures are sent. The capsule is never modified, and a capsule
whose seal does not verify is refused.

## Status values

| `status` | Meaning |
|---|---|
| `local_only` | No destination given; nothing remote was looked up. |
| `dry_run` | The run is readable and the tags would be written. |
| `published` | Tags written and read back. |
| `already_linked` | Both tags already hold these values. |
| `conflict` | A tag holds a different value. Nothing is overwritten. |
| `run_unavailable` | The run could not be read. |
| `run_deleted` | The run is deleted. A finished run can still be tagged. |
| `write_failed` | A tag write was refused or failed; `tags_written` lists any that succeeded. |
| `readback_failed`, `readback_mismatch` | Written, but not confirmed. |

## Checking a link later

`check_link(receipt, capsule, client=...)` says whether the capsule still has the recorded digest
and whether the tags `matches`, `differs` or are `missing`.

## Limits

- An MLflow tag is mutable. Anyone who can write to the run can change it. A tag is a pointer,
  not proof of what ran.
- The receipt is a plain unsigned file. Keep it where you would keep other evidence.
- The link does not show that the MLflow run and the capsule describe the same execution; you
  assert that when you make the link.
- The digest ignores `scores.jsonl` and `comments.jsonl`, so annotating a capsule keeps the link.

## Publishing offline runs later

**Status: experimental.** Python API only; there is no `nova` command for it.

A job on an air-gapped node, for example under SLURM, captures as usual and contacts no tracking
server. After the job, on a host that can reach MLflow, `publish_run` creates one MLflow run for a
finished capsule in an experiment you name. You start it; nothing publishes on its own.

```python
from pathlib import Path

from novafabric.interop.mlflow_link import MlflowLinkError
from novafabric.interop.mlflow_sync import publish_run

for capsule in sorted(p for p in Path("path/to/capsules").iterdir() if p.is_dir()):
    try:
        # A dry run is the default. Without a tracking_uri it contacts nothing
        # and receipt.tags lists what would be sent.
        receipt = publish_run(
            capsule,
            experiment_id="<experiment-id>",
            tracking_uri="http://127.0.0.1:5000",
            dry_run=False,
        )
    except MlflowLinkError as exc:
        print(capsule.name, "skipped:", exc)
        continue
    print(capsule.name, receipt.status, receipt.mlflow_run_id)
```

### What is sent

The run is named after the capsule run id and gets these tags, and nothing else from the capsule:

| Tag | Value | Sent when |
|---|---|---|
| `novafabric.capsule.run_id`, `novafabric.sync.record_id` | Capsule run id | Always |
| `novafabric.capsule.digest` | Capsule digest | Always |
| `novafabric.capsule.global_run_id`, `novafabric.capsule.parent_run_id` | Ids shared by the capsules of a distributed job | Recorded in the capsule |
| `novafabric.capsule.rank` | Worker rank | Recorded in the capsule |
| `novafabric.slurm.job_id`, `.array_job_id`, `.array_task_id` | SLURM numbers | Recorded in the capsule |

No prompts, responses, environment, command line, file paths, host names, partition or cluster
names, metrics or timings are sent. A value that does not look like an identifier is left out. The
capsule is not modified, and the receipt is returned to you rather than written anywhere.

The MLflow run is closed as `FINISHED`. That is the state of the published record, **not the
outcome of the job**: the outcome stays in the capsule.

### Status values

| `status` | Meaning |
|---|---|
| `local_only` | No destination given; `tags` is the preview. |
| `dry_run` | No run exists for this capsule; one would be created. |
| `published` | Run created and its tags read back. |
| `already_published` | The experiment already has a run for this capsule, including one tagged by `link_run`. |
| `conflict` | A run has this capsule run id and a different digest. Nothing is written. |
| `run_deleted` | The run for this capsule was deleted. It is not created again. |
| `run_unavailable` | The experiment could not be searched, so nothing was created. |
| `write_failed` | The run could not be created, or the answer was lost. Publishing again is safe. |
| `terminate_failed` | Created but not closed. Publishing again closes it. |
| `readback_failed`, `readback_mismatch` | Created, but not confirmed. |

`publish_run` refuses, by raising `MlflowLinkError`, a capsule that is still `RUNNING` or whose
seal does not verify.

### Limits

- Publishing the same capsule twice creates one run, but two publishes running at the same moment
  can both create one, because MLflow has no unique constraint. Run one publisher per experiment.
- Each capsule becomes its own run, so every rank and retry that wrote a capsule appears
  separately. They are not nested under an MLflow parent run.
- As above, MLflow tags are mutable pointers, not evidence.

## Attesting a registry model version

**Status: experimental.** Python API only; there is no `nova` command for it.

`attest_model_version` reads one numbered version from the MLflow Model Registry and signs, with
your ed25519 key, an in-toto statement about a finished capsule's digest. The result is a DSSE
envelope that you keep **outside** the capsule. The capsule and the registry are not modified, and
no weights or artifacts are downloaded.

```python
import json
from pathlib import Path

from novafabric.evidence.signing import LocalSigner
from novafabric.interop.mlflow_registry import (
    attest_model_version,
    verify_model_version_attestation,
)

capsule = "path/to/capsule"
envelope = attest_model_version(
    capsule,
    "<model-name>",
    "3",  # a version number; aliases and stages are refused because they move
    signer=LocalSigner(Path("path/to/private.pem")),
    tracking_uri="http://127.0.0.1:5000",
)
Path("model-version.dsse.json").write_text(json.dumps(envelope))

# Later, offline, with a public key you already trust.
predicate = verify_model_version_attestation(
    envelope, capsule, Path("path/to/public.pem").read_bytes()
)
```

The statement holds the model name and version, the version's source run id and status, the
tracking destination without credentials, the capsule run id and seal status, the time of the read,
and the limits below. The source URI, description, tags and user ids are left out.

Verification fails if the signature does not match your key or the capsule digest has changed. As
for the back-link, `scores.jsonl` and `comments.jsonl` are not part of the digest.

### What it does not prove

- That the run loaded or called this model. You chose which version to pair with which capsule.
- What the model contains. Weights are not fetched or hashed (`weightsDigestVerified` is `false`).
- That the registry held the same record when the run happened, or holds it now.
- That the registry, or whoever can write to it, is honest.
- Any approval, stage or promotion.
