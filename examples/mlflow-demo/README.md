# MLflow + NovaFabric, offline

**Use this when you want to** see what NovaFabric adds beside MLflow, including what happens when
MLflow is down or a record is altered, without installing or running MLflow.

**Status: experimental.** MLflow here is **simulated**
([`simulated_mlflow.py`](simulated_mlflow.py), in memory). The demo has not been run against an
MLflow server. All data is invented; there is no model, API key or network call.

```bash
uv run python examples/mlflow-demo/run.py /tmp/nova-mlflow-demo   # a directory that does not exist
```

## What it does, and where to look in `report.json`

| Key | Step | What you should see |
|---|---|---|
| `verify`, `decision`, `diff` | `nova capture` of the same agent twice with a different threshold, then `nova verify` and `nova diff` | Both seals valid; `no-action` against `page-oncall`; `read_threshold` changed |
| `link` | `link_run` on an existing run, dry run then write | `dry_run`, then `published` |
| `outage` | `publish_run` while MLflow is unreachable, then again | `run_unavailable`, the capsule still verifies, then `published` and `already_published` |
| `lost_response` | The run is created but the answer is lost | `write_failed`, then `already_published`: no second run |
| `origin` | A native capture beside a capsule imported from an OTLP trace | Only the imported one says `capture_level: ingested-otlp` |
| `mlflow_tags` | Everything that reached the simulated MLflow | Identifiers and capsule digests |
| `tampered_capsule` | The recorded output is edited in a copy | `nova verify` exits 1 and `link_run` refuses it |
| `altered_tag` | The digest tag is overwritten on the run | The capsule still matches its receipt, the tag `differs`, linking again is a `conflict` |

The API behind each step is described in the [MLflow guide](../../docs/integrations/mlflow.md).

## What this does not show

- **Imported is not native.** The imported capsule comes from a hand-written OTLP trace and holds
  only what the trace said. The MLflow tags do not tell the two apart; read the capsule.
- **The seal is self-asserted.** `nova seal init` makes a local key, so a valid seal shows the
  files did not change after sealing, not who made them.
- **MLflow tags are mutable pointers**, not evidence.

## Remaining (not done)

- Run against a real, locally secured MLflow server with its SQL store, including MLflow
  evaluation and tracing.
- Optional `nova serve` in the same composition.
- Installation from a built wheel into a clean environment.
- **Performance study**: CPU, memory, p50/p95 latency and bytes, capture disabled against enabled,
  with pinned fixtures. Nothing has been measured, so there are no figures here.
