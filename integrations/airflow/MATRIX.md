# Security and claims matrix of the Airflow operators

*Status: experimental.* What `novafabric-airflow` was seen to do, and by what. The
[README](README.md) says how to use it.

**How to read "Backed by".**

- `test_….py::name` is a test under `tests/`. It runs without Airflow: the operators run
  against a stand-in for the Task SDK. Where the case needs it, the test runs the real `nova`.
- `live:name` is a check of [`live/check.py`](live/check.py) on a real Airflow, listed under
  [Recorded runs](#recorded-runs).
- `run:name` is one recorded measurement or scan. Nothing repeats it by itself.
- **untested** means just that. Do not rely on it.

## Task outcomes

| Case | What happens | Backed by |
|---|---|---|
| Success | The capsule is written, and `NovaVerifyOperator` gives `VALID` | `live:capture-and-verify` `test_airflow_provider.py::test_capture_then_verify` |
| Failed command | The task fails, the exit code is kept and there is a capsule | `live:exit-code` `test_airflow_provider.py::test_failed_command_raises_after_pushing_the_reference` |
| Retries | Each try keeps its own capsule | `live:retries` `test_airflow_receipts.py::test_mapped_tasks_keep_their_own_receipts_over_retries` |
| Mapped tasks | Each map index keeps its own capsule | `live:mapped-tasks` `test_airflow_lineage.py::test_mapped_tasks_and_retries_keep_their_own_capsule` |
| Success and failure in the example DAG | Each leaves a valid capsule; delivery runs only after success | `live:example-dag` |

## Interruption and outage

| Case | What happens | Backed by |
|---|---|---|
| `execution_timeout` | The command is ended, and its capsule says `aborted` | `live:timeout` `test_airflow_provider.py::test_an_interrupted_task_ends_the_agent_and_keeps_its_capsule` |
| Task marked failed while it runs | The same | `live:killed` `test_airflow_provider.py::test_an_interrupted_task_ends_the_agent_and_keeps_its_capsule` |
| Task killed before the command started | Nothing runs | `test_airflow_provider.py::test_a_task_killed_before_the_command_starts_runs_nothing` |
| Worker process lost to SIGKILL | No receipt, and the command runs on; the gate does not pass | `test_airflow_provider.py::test_limit_a_worker_lost_to_sigkill_leaves_no_receipt_and_the_command_runs_on` |
| `nova` not found | The command runs uncaptured; the check fails | `live:fail-open` `test_airflow_provider.py::test_missing_nova_runs_the_command_uncaptured` |
| `nova` found but cannot be started | The command runs uncaptured | `test_airflow_security.py::test_a_nova_that_cannot_be_started_runs_the_command_uncaptured` `test_example_airflow_dag.py::test_a_nova_that_cannot_be_started_runs_the_command_uncaptured` |
| `nova` starts and fails before the command | **Limit:** the task fails and the command does not run | `test_airflow_security.py::test_limit_a_nova_that_fails_before_the_command_fails_the_attempt` |
| Capsule root missing | Not created; the command runs uncaptured | `test_airflow_provider.py::test_unusable_root_is_not_created` |
| Receipt cannot be written | Logged; the task goes on | `test_airflow_provider.py::test_receipt_is_written_and_its_failure_does_not_fail_the_task` |
| Storage error when the capsule is flushed (simulated) | The archive state is `UNKNOWN` | `test_airflow_archive.py::test_storage_failure_at_capture_reads_unknown` |
| `nova` hangs in the check | `UNAVAILABLE`, not a pass | `test_airflow_security.py::test_a_check_that_hangs_is_unavailable_and_not_a_pass` |
| Scheduler answer or receipt store missing | The completeness gate gives `UNKNOWN` | `test_airflow_completeness.py::test_an_unavailable_source_is_unknown_not_pass` |

## Injection and hostile input

| Case | What happens | Backed by |
|---|---|---|
| Shell text in DAG conf, params or a run id | It stays one argument; no shell runs it | `live:hostile-values` `live:templated-argument` `test_airflow_security.py::test_hostile_values_reach_nova_as_single_arguments` `test_airflow_security.py::test_the_real_nova_hands_hostile_arguments_to_the_command_unchanged` |
| Hostile capsule path | A state, never a pass | `test_airflow_security.py::test_a_bad_capsule_path_gets_a_state_and_never_passes` `test_airflow_security.py::test_one_receipt_with_a_bad_path_does_not_stop_a_report` `test_airflow_security.py::test_a_hostile_capsule_path_is_one_argument_of_the_lineage_export` |
| Hostile file names in a capsule | The digest is the one NovaFabric computes | `test_airflow_security.py::test_hostile_file_names_in_a_capsule_give_novafabrics_own_digest` |
| Links, pipes and folders in the receipt store | Rejected, not followed | `test_airflow_security.py::test_planted_entries_in_the_receipt_store_are_rejected_not_followed` |
| Fake secrets from conf, params, a connection and the environment: known token shapes, a password in a URL or after `--password` | Not found in the capsule, receipts, XCom, log or events | `live:fake-token` `live:token-routes` `test_airflow_security.py::test_fake_tokens_reach_the_command_and_no_evidence` `test_airflow_security.py::test_an_uncaptured_command_with_tokens_logs_none_of_them` |
| A secret-like run id in OpenLineage events | `[REDACTED]` | `live:lineage-secret` `test_airflow_lineage.py::test_a_secret_like_run_id_never_reaches_an_event` |
| A password without a known shape, as a bare argument | Expected to be kept (see the README) | untested |

## Tamper and corruption

| Case | What happens | Backed by |
|---|---|---|
| Sealed capsule edited | `nova verify` refuses it | `live:bad-signature` |
| Unsealed capsule edited, checked without `require_seal` | **Limit:** `VALID`; the check is structural | `test_airflow_security.py::test_limit_an_edited_unsealed_capsule_passes_the_structural_check` |
| Self-made signing key | **Limit:** passes unless `ca_bundle` is set | `test_airflow_provider.py::test_limit_a_self_made_key_passes_only_without_a_ca_bundle` |
| Signed capsule of another run copied into this try's directory | **Limit:** passes | `test_airflow_provider.py::test_limit_a_signed_capsule_copied_into_this_trys_directory_passes` |
| Reference to another run's or try's capsule | `INVALID` | `test_airflow_provider.py::test_reference_to_another_attempts_capsule_is_invalid` |
| Capsule changed, partial or lost after capture | Archive state `UNKNOWN` | `live:archive-states` `test_airflow_archive.py::test_damage_after_capture_reads_unknown` |
| Root not declared durable, root in memory, or file system not on the DAG's list | The command succeeds, the evidence is `VALID`, the archive state is `UNKNOWN`, and `require_archived=True` fails | `live:archive-states` `test_airflow_archive.py::test_a_disk_nobody_declared_durable_is_never_archived` `test_airflow_archive.py::test_storage_lost_with_the_machine_is_never_archived` `test_airflow_archive.py::test_with_a_list_only_a_listed_file_system_is_archived` |
| Read-back before `ARCHIVED` | The kernel is asked to drop the cached copy first (advice only) | `test_airflow_archive.py::test_the_read_back_asks_storage_and_not_the_page_cache` |
| Receipt withheld, or capsule changed, before the gate | The gate fails; only the step behind it stops | `live:gate-withheld` `live:gate-changed` |
| Forged or misfiled receipt | Rejected | `test_airflow_receipts.py::test_forged_or_misfiled_receipts_are_rejected` |
| Corrupted Evidence Bundle of an attempt | `nova verify` exits 1 | `test_airflow_security.py::test_a_corrupted_evidence_bundle_of_an_attempt_does_not_verify` |

## Invalid type or schema

| Case | What happens | Backed by |
|---|---|---|
| `command` or rendered `arguments` of the wrong type | Refused | `test_airflow_provider.py::test_command_must_be_a_list_and_is_not_templated` `test_airflow_provider.py::test_bad_rendered_arguments_are_refused` |
| XCom reference of the wrong type | Never a pass; `nova` is not asked | `test_airflow_security.py::test_a_reference_of_the_wrong_type_never_passes` |
| Capsule with a field of the wrong type | `INVALID` | `test_airflow_security.py::test_a_capsule_with_a_field_of_the_wrong_type_is_refused_by_nova` |
| Malformed or foreign REST pages | The gate gives `UNKNOWN` | `test_airflow_completeness.py::test_an_incomplete_or_foreign_listing_is_unknown` |

## Missing optional parts and other versions

| Case | What happens | Backed by |
|---|---|---|
| No Airflow | The package imports; an operator says what it needs | `test_airflow_provider.py::test_without_airflow_the_package_imports_and_operators_explain` |
| Reading evidence without Airflow, MLflow, OpenLineage or NovaFabric installed | The reader modules import with the standard library only | `test_airflow_security.py::test_the_readers_need_nothing_but_the_standard_library` |
| NovaFabric's environment | No Airflow is installed or imported there | `live:core-without-airflow` |
| Installation into Airflow 3.4.1 | `pip check` passes and Airflow lists the provider | `live:provider-install` |
| Every DAG file of the check, parsed by the installed Airflow | No import error | `live:dag-parse` |
| Python, Airflow, Task SDK, providers, NovaFabric and MLflow versions of a run | Written to `versions.json` and [listed](README.md#verified-versions) | `live:installed-versions` |
| What the package touches of Airflow ([boundary](ASSESSMENT.md)) | Only `airflow.sdk`; no database module and no network module | `test_airflow_boundary.py::test_the_package_uses_only_the_public_task_sdk_and_opens_no_database` |
| Older Airflow | Refused when the DAG is parsed | `test_airflow_versions.py::test_an_older_airflow_is_refused_and_named` |
| Newer or unknown Airflow | A warning; the operators are used | `test_airflow_versions.py::test_a_newer_or_unknown_airflow_loads_with_a_warning` |

## Replay

| Case | What happens | Backed by |
|---|---|---|
| A call that mocked replay cannot serve | Refused, and the command is not run again | `test_airflow_security.py::test_an_attempt_that_replay_cannot_serve_is_refused_and_not_run_again` |
| Replay of a shell command | Never called faithful | `test_airflow_security.py::test_replay_of_a_shell_command_attempt_is_never_called_faithful` |

## Completeness gate, OpenLineage and MLflow

| Case | What happens | Backed by |
|---|---|---|
| Complete DAG run | `PASS` | `live:gate-pass` `test_airflow_completeness.py::test_complete_run_with_a_retry_and_mapped_tasks_passes` |
| Mapped task stopped by hand (made task states, no live gate run) | Marked `failed` or `success`: `FAIL` if it never ran or left no capsule; with its capsule the evidence is complete. Marked `skipped`: without `may_skip`, `FAIL` even with its capsule; with `may_skip`, `PASS` even if it never ran or its latest try left no receipt | `test_airflow_completeness.py::test_a_mapped_task_stopped_by_hand_is_not_a_pass_without_its_capsule` `test_airflow_completeness.py::test_a_mapped_task_stopped_by_hand_with_its_capsule_is_complete_evidence` `test_airflow_completeness.py::test_may_skip_passes_a_skipped_mapped_task_without_a_receipt` `test_airflow_completeness.py::test_a_skipped_mapped_task_needs_may_skip_even_with_its_capsule` |
| Deployment names | A receipt matches its own deployment only | `live:deployment` `test_airflow_receipts.py::test_a_missing_deployment_is_unknown_and_never_equal` |
| Tries joined to capsules | A try that never ran is `UNKNOWN` | `live:lineage-tries` `test_airflow_lineage.py::test_a_missing_receipt_or_another_dag_is_unknown` |
| Events beside Airflow's OpenLineage provider | No run is reported twice, and the parent run is named | `live:lineage-no-double` `live:lineage-parent` |
| Join to MLflow runs | Tries, backfills and DAGs stay apart | `live:join-tries` `live:join-backfill` `live:join-other-dag` |
| A missing side, or two MLflow runs for one capsule | `UNKNOWN` or `CONFLICT`; none is guessed | `live:join-missing` `live:join-two-candidates` |
| Task loops | Iterations are counted apart (made data, no real loop) | `test_airflow_completeness.py::test_every_loop_iteration_with_its_capsules_passes` |

## Quality and security checks

| Case | Result | Backed by |
|---|---|---|
| Static security rules (ruff `S`) on the operators and the example | Nothing but three reviewed kinds: one `assert`, the word `PASS` read as a password, and starting a process from a list | `test_airflow_security.py::test_the_static_security_rules_find_nothing_but_the_reviewed_kinds` |
| Bandit on the same code | No finding of medium or high severity | `run:bandit` |
| Known vulnerabilities in what the Task SDK installs | None reported on that day | `run:pip-audit` |
| Overhead of a captured and a verified task | About 0.7 s and 0.5 to 0.9 s ([table](README.md#check-it-on-a-real-airflow)) | `run:overhead` |
| Independent security review or penetration test | None | untested |

## Not tested

| Case | What to expect | Backed by |
|---|---|---|
| Airflow versions other than 3.4.1 | Unknown | untested |
| Celery, Kubernetes and other executors; workers on several machines | Unknown | untested |
| Restart or outage of the Airflow database, API server or scheduler during a task | Unknown | untested |
| Full disk while `nova` writes the capsule | Unknown | untested |
| Upgrade of the package under a running Airflow | Unknown | untested |
| `durable_capsule_root` on shared storage of several machines, or in Kubernetes | Unknown: the live run uses one local disk and memory | untested |
| Receiving the events in an OpenLineage backend | Unknown | untested |
| Command output large enough to matter for overhead | Unknown | untested |

## Recorded runs

| Run | When | What ran | Result |
|---|---|---|---|
| `run:live` | 2026-12-24 | [`airflow-live` on GitHub](https://github.com/MSKazemi/novafabric/actions/runs/51647426834), commit `7d9f37b5`: Airflow 3.4.1, MLflow 3.19.0, Python 3.12, `LocalExecutor`, NovaFabric built from that commit | 28 checks, 0 failed |
| `run:archive` | 2026-12-29 | [`live/check.py`](live/check.py) on one Linux machine: Airflow 3.4.1, Python 3.12, `LocalExecutor`, NovaFabric built from the checkout, capsules on a local disk and, for one case, in `/dev/shm` | 29 checks, 0 failed, `archive-states` among them |
| `run:versions` | 2026-12-29 | [`live/check.py`](live/check.py) with an environment of its own for each of Python 3.12, 3.13 and 3.14; the [versions](README.md#verified-versions) | 31 checks, 0 failed, on each |
| `run:pip-audit-live` | 2026-12-29 | `pip-audit` 2.10.1 on the 140 packages of the live check's Airflow environment, Python 3.12, Linux | No known vulnerability reported; `novafabric-airflow` is not on PyPI and was not audited |
| `run:overhead` | 2026-12-24 | [`live/overhead.py`](live/overhead.py), 50 rounds; the machine is in the [README](README.md#check-it-on-a-real-airflow) | See the table there |
| `run:bandit` | 2026-12-26 | `bandit` 1.9.4 on `integrations/airflow/src` and `examples/airflow-dag` | 10 findings of low severity, 0 medium, 0 high |
| `run:pip-audit` | 2026-12-26 | `pip-audit` 2.10.1 on the 134 packages that `apache-airflow-task-sdk` 1.4.1 resolves to with the constraints of Airflow 3.4.1, Python 3.12, Linux | No known vulnerability reported |

The checks that passed in `run:live`: `core-without-airflow`, `provider-install`,
`example-dag`, `capture-and-verify`, `exit-code`, `retries`, `mapped-tasks`,
`templated-argument`, `fail-open`, `fake-token`, `hostile-values`, `token-routes`, `timeout`,
`killed`, `gate-pass`, `gate-withheld`, `gate-changed`, `bad-signature`, `deployment`,
`lineage-tries`, `lineage-secret`, `lineage-no-double`, `lineage-parent`, `join-tries`,
`join-backfill`, `join-other-dag`, `join-missing`, `join-two-candidates`.

The checks that passed in `run:versions` are those of `run:live` and `archive-states`,
`dag-parse` and `installed-versions`.

`run:archive` covers what changed after `run:live`: `ARCHIVED` needs `durable_capsule_root=True`,
and the read-back asks storage. A `nova` that cannot be started no longer stops the command;
that change has the tests above and no live case of its own.
