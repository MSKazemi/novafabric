# What Ray evidence shows, by source (experimental)

One table per source of evidence: what you see when something is missing, partial, altered,
stale, forged or in conflict, and the test that shows it. The guides say how to use each source:
[Ray Core](ray-core.md), [Ray Train](ray-train.md), [Ray Serve](ray-serve.md) and
[Ray Core on KubeRay](kuberay-rayjob.md).

The tests run without Ray; they use stand-ins. A test named `test_live_...` needs Ray installed
and is skipped without it.

The Ray adapters write capsules to a directory and send nothing to a collector. So there is no
collector outage to lose Ray evidence in; an outage of the capsule store can lose it.

## Ray Core: a task or an actor method (the worker)

| Case | What you see | Test |
|---|---|---|
| Missing: the store was away | The call is named in `missing_logical_ids`; the report says `partial` | `tests/evidence/test_ray_attempts.py::test_a_store_that_was_away_leaves_the_operation_named_as_missing` |
| Missing: no list of expected calls | The report says `unknown`, never `complete` | `tests/evidence/test_ray_attempts.py::test_expected_set_decides_complete_partial_or_unknown` |
| Missing: the process died in a call | An unfinished capsule, rejected as `incomplete_capture` | `tests/adapters/test_ray_core_adapter.py::test_a_process_that_dies_in_a_call_leaves_an_unfinished_capsule` |
| Partial: a copy stopped half way | `damaged_copy`; never `complete` | `tests/evidence/test_ray_attempts.py::test_a_collection_that_stopped_half_way_is_never_complete` |
| Altered context | Ignored; the call still runs | `tests/adapters/test_ray_core_adapter.py::test_an_altered_context_is_ignored_and_the_call_still_runs` |
| Forged: an edited unsealed capsule | **Believed.** Only a seal shows the change | `tests/evidence/test_ray_attempts.py::test_only_a_seal_shows_that_a_claim_was_changed` |
| Conflicting: one run id, two contents | Listed in `conflicts`; neither copy counts | `tests/evidence/test_ray_attempts.py::test_same_capsule_id_with_another_digest_is_invalid` |
| A link out of a capsule | The capsule is rejected as `unreadable` | `tests/evidence/test_ray_attempts.py::test_unusable_input_is_reported_and_is_never_complete` |
| Very long identifiers | Bounded | `tests/adapters/test_ray_core_adapter.py::test_context_identifiers_are_bounded` |
| Secrets in the task's environment or error | Not in the capsule | `tests/adapters/test_ray_assurance.py::test_task_secrets_do_not_reach_a_capsule` |

## Ray Train (the workers of one run)

| Case | What you see | Test |
|---|---|---|
| Missing: a worker's capture did not start | Its rank is in `missing_ranks` | `tests/adapters/test_ray_train_failures.py::test_a_worker_whose_capture_could_not_start_is_missing` |
| Missing: a whole earlier execution | **Not seen.** The report can read `complete`, with `attempts_observed: lower_bound` | `tests/adapters/test_ray_train_failures.py::test_a_lost_worker_cannot_be_seen_so_the_report_says_lower_bound` |
| Partial: a worker capsule only partly copied | `damaged_copy` and a missing rank | `tests/adapters/test_ray_train_failures.py::test_a_worker_capsule_that_was_only_partly_copied` |
| Stale: capsules of two attempts together | `partial`, with `repeated_ranks` | `tests/adapters/test_ray_train_failures.py::test_halves_of_two_attempts_do_not_make_a_whole_run` |
| Unchecked claim of a digest | Recorded as `self_reported` | `tests/adapters/test_ray_train_adapter.py::test_what_cannot_be_verified_is_only_ever_self_reported` |
| Conflicting: one capsule, two contents | `conflicts` and a missing rank | `tests/adapters/test_ray_train_failures.py::test_one_capsule_with_two_contents_is_a_conflict` |
| Credentials in a checkpoint reference | Removed | `tests/adapters/test_ray_assurance.py::test_a_bad_ref_keeps_the_digest_and_queries_are_removed` |

## Ray Serve (the replica) and the calling client

| Case | What you see | Test |
|---|---|---|
| Missing: receipts dropped under load | A later receipt says how many | `tests/adapters/test_ray_serve_adapter.py::test_a_later_receipt_says_how_many_were_lost` |
| Missing: one side of a join | Listed as a call without a receipt, or a receipt without a call; nothing is guessed | `tests/evidence/test_ray_serve_join.py::test_what_is_missing_on_either_side_is_listed_and_not_guessed` |
| Partial: a cancelled request | The receipt is `partial` | `tests/adapters/test_ray_serve_adapter.py::test_a_cancelled_request_is_partial` |
| Stale: model files read once | Files that cannot be read give `unknown`. A later change is not seen until the replica restarts | `tests/adapters/test_ray_serve_adapter.py::test_model_files_that_cannot_be_read_are_not_verified` |
| Altered copy | `damaged_copy`; a copy delivered twice counts once | `tests/evidence/test_ray_serve_join.py::test_an_altered_or_repeated_delivery_is_not_counted` |
| Forged or copied request id (the client chooses it) | `ambiguous`; nothing is picked | `tests/evidence/test_ray_serve_join.py::test_a_copied_or_forged_id_is_ambiguous_and_nothing_is_picked` |
| Another client's receipts (another tenant) | Left over, not joined | `tests/evidence/test_ray_serve_join.py::test_receipts_of_another_tenants_client_are_left_over` |
| Conflicting: a receipt given as a client call, or the reverse | Rejected | `tests/evidence/test_ray_serve_join.py::test_neither_side_can_stand_in_for_the_other` |
| Secret as a model id | Masked | `tests/adapters/test_ray_assurance.py::test_a_secret_model_id_in_a_serve_request_is_masked` |

Ray itself has no tenant boundary, and these rows are not a claim of one.

## The offline reader

| Case | What you see | Test |
|---|---|---|
| Unsealed capsule | Never `verified` | `tests/evidence/test_ray_completeness_assurance.py::test_an_unsealed_capsule_is_never_verified` |
| Rewritten and sealed again with another key | Never `verified` | `tests/evidence/test_ray_completeness_assurance.py::test_a_claim_resealed_with_another_key_is_never_verified` |
| A removed seal | Refused on a host whose seal log knows the run; elsewhere it reads as never sealed | `tests/evidence/test_ray_report_seals.py::test_a_removed_seal_is_refused_where_the_seal_log_knows_the_run` |
| Replaying a captured task | No mode runs it again, starts a process or opens a connection | `tests/adapters/test_ray_assurance.py::test_no_replay_mode_runs_a_captured_ray_task_again` |

## Cost

Measured once for Ray Serve, on one machine: [requests per second, p50, p95, receipts kept,
delay until the receipt is written and disk use](ray-serve.md#measured-once). The overhead of Ray
Core capture is in [its guide](ray-core.md). Nothing is measured for Ray Train or on KubeRay.

## Go or no-go, by claim

| Claim | Answer | Why |
|---|---|---|
| "This observed task, worker or request ran, and these gaps are known" | Go, as experimental | The rows above |
| "Nothing is missing" | Go only for Ray Core with your own list of expected calls, and for the ranks of a Train run; no-go for Serve | Earlier Train executions and dropped Serve receipts can be unseen |
| "Nobody altered this" | Go only for sealed capsules checked against a pinned key or CA | An unsealed capsule can claim anything |
| "These model weights answered" | No-go | A digest says what was on disk, not what was loaded |
| "The run can be replayed" | No-go | No command is recorded |
| "A complete request log" | No-go | Receipts are dropped under load |
| "Ready for production or for several nodes" | No-go | Tried on one machine and one-node clusters only |
| "Meets AIUC-1, ISO or another standard" | No-go | This page claims no conformance |

RayService, Ray Client, Tune on KubeRay and several Kubernetes nodes have not been tried.
