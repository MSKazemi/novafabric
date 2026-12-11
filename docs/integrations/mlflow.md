# MLflow run back-link

**Status: experimental.** Python API only; there is no `nova` command for it.

Given an MLflow run, find the local evidence for it. `link_run` records which Run Capsule belongs
to which MLflow run, and can optionally write that reference onto the run as two tags.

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

Only two tags: `novafabric.capsule.digest` and `novafabric.capsule.run_id`. No capsule files,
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
