# MLflow + NovaFabric, offline

**Use this when you want to** see what NovaFabric adds beside MLflow, including what happens when
MLflow is down or a record is altered, without installing or running MLflow.

**Status: experimental.** MLflow here is **simulated**
([`simulated_mlflow.py`](simulated_mlflow.py), in memory). The demo has not been run against an
MLflow server. All data is invented; there is no model, API key or network call.

## Run it

You need Linux, Python 3.12 or later with `venv`, and a checkout of this repository. From
its top folder:

```bash
python3 -m venv ~/nova-mlflow-demo/venv
~/nova-mlflow-demo/venv/bin/pip install .
~/nova-mlflow-demo/venv/bin/python examples/mlflow-demo/run.py ~/nova-mlflow-demo/out
```

The installation downloads NovaFabric's own dependencies; the demo itself uses no network. It
prints the report, writes it to `~/nova-mlflow-demo/out/report.json` and ends with *Every step was
as expected.* If a step shows something else than the table below, it says which one and exits 1.
To run it again, name another output directory.

Then look at the capsules yourself:

```bash
~/nova-mlflow-demo/venv/bin/nova verify ~/nova-mlflow-demo/out/capsules/baseline/*/
~/nova-mlflow-demo/venv/bin/nova diff ~/nova-mlflow-demo/out/capsules/baseline/*/ ~/nova-mlflow-demo/out/capsules/regressed/*/
~/nova-mlflow-demo/venv/bin/nova verify ~/nova-mlflow-demo/out/tampered   # exits 1: outputs/stdout.txt was modified
```

Everything is in `~/nova-mlflow-demo`; delete that folder when you are done.

### In a container instead (not run yet)

[`compose.yaml`](compose.yaml) runs the same demo with no network. It has been written and
**not yet built or run**.

```sh
docker compose -f examples/mlflow-demo/compose.yaml run --rm demo
```

The build downloads the base images and dependencies. The report is printed; the capsules stay in
the container, which `--rm` removes.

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
| `novafabric` | | The version that ran, and whether it was installed or read from a source tree |
| `seconds` | | How long each step took in this run |

The API behind each step is described in the [MLflow guide](../../docs/integrations/mlflow.md).

## How long it takes

`seconds` is one run on your machine. Most of it is starting the `nova` command eight times,
so it says nothing about what capture adds to a workload.

## What this does not show

- **Imported is not native.** The imported capsule comes from a hand-written OTLP trace and holds
  only what the trace said. The MLflow tags do not tell the two apart; read the capsule.
- **The seal is self-asserted.** `nova seal init` makes a local key, so a valid seal shows the
  files did not change after sealing, not who made them.
- **MLflow tags are mutable pointers**, not evidence.

## Not in this demo

- **A real MLflow server**, with its evaluation, its tracing and `nova serve`:
  [`integrations/mlflow/`](../../integrations/mlflow/README.md) checks the same functions against one.
- **Performance study**: CPU, memory, p50/p95 latency and bytes, capture disabled against enabled.
  Not done. The script for it,
  [`scripts/bench_mlflow_demo_capture.py`](../../scripts/bench_mlflow_demo_capture.py), is written
  and **not yet run**.
