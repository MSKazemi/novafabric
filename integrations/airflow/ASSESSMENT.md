# Integration boundary, security and licence assessment of the Airflow operators

*Status: experimental.* For `novafabric-airflow` 0.1.0, written on 2026-12-29. It is the
authors' own assessment: no independent security review or penetration test has been done.
The [matrix](MATRIX.md) says which case is backed by which test.

## Boundary with Airflow

The package uses Airflow's public Task SDK and nothing else of Airflow.

| Touch point | Used for |
|---|---|
| `airflow.sdk.BaseOperator` | The only Airflow import, in `operators.py` |
| Task instance: `dag_id`, `run_id`, `task_id`, `map_index`, `try_number`, `loop` (Airflow 3.4) | The identity of an attempt. Reported by Airflow, signed by nobody |
| Task instance: `xcom_push`, `xcom_pull` | A small reference to the capsule: identifiers, path, statuses, digest |
| Provider entry point `apache_airflow_provider` | So that `airflow providers list` names the package |

- **REST API.** The package calls none. `completeness.task_states` reads pages of
  `GET /api/v2/dags/{dag_id}/dagRuns/{run_id}/taskInstances` that you fetch with your own
  credentials.
- **Metadata database.** Never opened. The package imports neither `airflow.models`,
  `airflow.settings` nor SQLAlchemy; `tests/test_airflow_boundary.py` fails if it does.
- **Network.** None. The same test refuses socket and HTTP modules.
- **Configuration.** No Airflow setting is changed, no plugin is installed and there is no
  `--runner airflow`.

## Boundary with NovaFabric

The operators and readers start the `nova` command line, as a list of arguments and never
through a shell. NovaFabric is not imported, so it can live in its own environment.

| Command | Used by |
|---|---|
| `nova capture --output-dir DIR -- COMMAND` | `NovaCaptureOperator` |
| `nova validate CAPSULE` | `NovaVerifyOperator`, the completeness gate |
| `nova verify [--ca-bundle FILE] CAPSULE` | The same, with `require_seal` |
| `nova lineage emit-openlineage CAPSULE --output FILE` | `lineage.correlate` |

**Packaging.** A separate, optional package that is not published. NovaFabric itself has no
Airflow dependency, and no NovaFabric command, schema or stored format was added for it.

## Security assessment

**Who is trusted.** The DAG author chooses the command and the settings. Whoever triggers a
DAG run can set `conf` and params, and is not trusted to choose a program. The command runs
with the worker's user and environment: the operators are not a sandbox. Whoever can write
the capsule or receipt store can change evidence.

| Threat | Control | What remains |
|---|---|---|
| A DAG run's values choose the program or reach a shell | `command` is not templated; `arguments` are passed as single arguments, without a shell | The command itself decides what an argument means |
| Secrets reach the capsule | NovaFabric's capture masking | A password of no known shape, as a bare argument, is kept |
| Secrets reach the task log or XCom | The command's output is discarded; XCom holds identifiers, path, statuses and a digest | Airflow itself stores and shows the rendered `arguments` |
| A capsule is edited | `require_seal` with `ca_bundle` | Without a seal the check is structural only; without `ca_bundle` any signer passes |
| A check borrows another attempt's capsule | The reference must match the attempt, and the capsule must lie in that attempt's directory | A signed capsule copied into that directory passes |
| A forged receipt | Strict reading; misfiled and malformed files are rejected | Receipts are unsigned: who can write the store can forge one |
| Paths, links and special files in a store | Links are never followed, special files never opened | None known |
| Evidence is lost and nobody notices | The check fails closed; the archive state is `UNKNOWN` unless confirmed | Durable storage is declared by you, not proven |
| Capture stops the workload | Capture is fail-open | A `nova` that starts and fails before the command fails the attempt |
| A hung `nova` or a huge DAG run | 120-second limit per `nova` call; 10,000 capsules per gate call | The calls run one after another |

**Scans.** On the package and `examples/airflow-dag`, ruff's `S` rules find only reviewed
kinds, and `bandit` 1.9.4 reported 10 findings of low severity, none of medium or high.
`pip-audit` 2.10.1 on the 140 packages of the live check's Airflow environment (Python 3.12,
2026-12-29) reported no known vulnerability; this package itself is not on PyPI and was not
audited by it. A scan of one day says nothing about later ones.

## Licence assessment

- **This package:** Apache-2.0. One runtime dependency, `apache-airflow-task-sdk`
  (Apache-2.0). The optional `[local]` extra adds NovaFabric (Apache-2.0). It ships no code
  of Airflow or of any other project.
- **What the live check installs beside it** (Airflow 3.4.1 with its constraints and the
  OpenLineage provider, Python 3.12, Linux; package metadata read on 2026-12-29): of 140
  distributions, 136 declare a permissive licence. The other four:
  `certifi` and `pathspec` are MPL-2.0; `text-unidecode` offers the Artistic License or the
  GPL; `openlineage_sql` declares none in its metadata, and the OpenLineage project it comes
  from is Apache-2.0.
- NovaFabric redistributes none of these. This is a reading of metadata, not legal advice.
