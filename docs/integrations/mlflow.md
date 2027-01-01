# MLflow

What NovaFabric does with MLflow today, and what it does not do.

**Checked against one real MLflow server.** On 2026-12-30 the functions marked "3.19.0" below ran
against an MLflow 3.19.0 tracking server (SQLite store, one Linux machine, NovaFabric from a
built wheel) with synthetic runs, and the results were read back through MLflow's REST API. The
[live check](../../integrations/mlflow/README.md) repeats that run. No other MLflow version has
been checked, so there is no version matrix. The other tests use stand-in clients; a few use
a local SQLite store and are skipped where `mlflow` is not installed, including the main CI. A
separate weekly [workflow](../ci.md) installs it and is not a required check. Try it on a test
experiment first.

## Support matrix

**works today** is usable and covered by tests; **experimental** may change and is Python or HTTP
only, except the one `nova` option in the table; **not available** is not built. "Since" is the first
release that has it.

The rows marked 0.124.0 need NovaFabric 0.124.0 or later. The published release before it is 0.122.0;
0.123.0 was never published.

| Capability | Status | Since | Tested against MLflow |
|---|---|---|---|
| Capture and verify a job that also uses MLflow (`nova capture`, `nova verify`). NovaFabric reads nothing from MLflow | works today | — | Not needed |
| [Link](#linking-a-run) an existing MLflow run to a capsule (`link_run`, `check_link`) | experimental | 0.111.0 | 3.19.0 |
| [Publish offline runs later](#publishing-offline-runs-later) (`publish_run`) | experimental | 0.124.0 | 3.19.0 |
| [Import human feedback](#importing-human-feedback) as scores (`import_feedback`) | experimental | 0.124.0 | 3.19.0 |
| [Export a capsule over OTLP](#exporting-a-capsule-over-otlp) (`export_capsule`) | experimental | 0.121.0 | 3.19.0, through the two rows below |
| Send it to MLflow tracing (`export_to_mlflow`) | experimental | 0.124.0 | 3.19.0 |
| Retry, queue and receipt for that export (`otlp_delivery`). The queue was not run against MLflow, only its single-capsule delivery | experimental | 0.124.0 | 3.19.0 |
| [Import MLflow traces over OTLP](#importing-mlflow-traces-over-otlp) into a capsule | experimental | 0.60.0 | 3.19.0 |
| [Record the prompt version a run loaded](#recording-the-prompt-version-a-run-loaded) (`record.external_prompt`) | experimental | 0.129.0 | 3.19.0 |
| [Drift trigger over saved score receipts](#drift-trigger-over-saved-receipts) (`evaluate_trigger`) | experimental | 0.129.0 | 3.19.0 |
| [Run lookup](#checking-that-a-run-id-exists): does a run ID exist (`lookup_run`) | experimental | 0.124.0 | 3.19.0 |
| [Score provenance receipts](#score-provenance-receipts) (`score_receipt`) | experimental | 0.124.0 | 3.19.0 |
| [Regression alarm over saved receipts](#regression-alarm-over-saved-receipts) (`score_window`, `window_alarm`) | experimental | 0.124.0 | Not needed |
| [Receipts beside a Ray Train run](ray-train.md#put-mlflow-beside-the-run) (`reconcile_train_mlflow`) | experimental | 0.129.0 | Not needed |
| [Name the registered model version](mlflow-registry.md) a run used, in the capsule or in a signed statement (`record_registered_model`, `attest_model_version`) | experimental | 0.124.0 | 3.19.0 |
| [Compare a run with a capsule](../cli-reference.md#nova-evidence-experimental-v0500-adr-0087) (`nova evidence completeness --coverage --mlflow-run`, `compare_run`). Only `compare_run` was run against MLflow; the `nova` options were tested with a stand-in client | experimental | 0.124.0 | 3.19.0 |
| [Proof card](proof-card.md): a summary of one offline verification, which you log on a run with your own client (`build_proof_card`) | experimental | 0.124.0 | 3.19.0 |
| [From a failing trace to a replayed fix](../../examples/mlflow-trace-to-fix/README.md): an example with made-up data, not a function. Its `run.py` simulates MLflow; the live check runs its agents, checks and handoff. The handoff (`handoff.py`) needs 0.129.0 | experimental | 0.124.0 | 3.19.0 |
| A `nova` command to link, publish, import or export, or an `mlflow` extra of the `novafabric` package | not available | — | — |

NovaFabric sends no metrics, parameters, models or artifacts to MLflow and writes no feedback back.
`import_feedback` never imports expectations, and feedback of a model judge or code only on request; a score
receipt records model-judge scores as `imported_unverified`. `novafabric.adapters.validate_run_id` checks
nothing and always returns `None`.

Limits of the run comparison and of the store address:

- Spans without a type are only counted in `mlflow_untyped_spans`; they do not make a side `not_readable`.
- A call count is `inconclusive`, not `same` or `different`, when the capsule shows that calls may be missing
  ([reasons](../cli-reference.md#nova-evidence-experimental-v0500-adr-0087)). Nothing on the MLflow side
  makes a count `inconclusive`: a trace MLflow sampled out, dropped or deleted is not looked for.
- Traces in an experiment you may not see are not counted, and nothing says so.
- A missing SQLite file is refused, but a missing file store (`./mlruns`) is not: MLflow creates the folder.
- Each report names, per side, the capture mode, the count that side states and the limits on it, and
  marks call counts that may be short in `lower_bound` (experimental, not in a release yet; [fields](../cli-reference.md#nova-evidence-experimental-v0500-adr-0087)).
  How many executions MLflow should hold is not knowable from it, so that number is always `null`.

## Native, imported, offline and signed evidence

The four words answer different questions, so one record can be imported and signed, or native and
unsigned.

| Kind | What it is here | What it does not show |
|---|---|---|
| **Native** | A capsule NovaFabric captured itself (`nova capture`, the SDK). Capture reads nothing from MLflow | Anything NovaFabric did not observe, including what the job logged to MLflow |
| **Imported** | Made from what MLflow reported: a capsule from [its OTLP traces](#importing-mlflow-traces-over-otlp) (`capture_mode: otel-import`), [feedback as scores](#importing-human-feedback), and [score receipts](#score-provenance-receipts) (`imported_unverified`) | That what MLflow reported happened, or that MLflow still holds it |
| **Offline** | Made or checked with no MLflow server: capture, `nova verify`, `link_run` and `publish_run` without a `tracking_uri`, `check_link` without a `client`, `score_window`, `window_alarm` and `verify_model_version_attestation` | What the MLflow run holds now |
| **Signed** | A [NovaSeal seal](../architecture/sealing-and-verification.md) on a capsule, or a signed [model version statement](mlflow-registry.md) | That the signed content is true: a signature shows it was not changed after signing |

- Capsules are sealed only once a signing profile exists (`nova seal init`). `nova verify` does not
  pass an unsealed capsule.
- Sealing an imported capsule does not make it native.
- **Not signed:** MLflow tags and runs, traces sent to MLflow, the link, publish, feedback, score and
  delivery receipts, the run comparison and the [proof card](proof-card.md).
- A score added to a sealed capsule is kept in the score store under `NOVAFABRIC_HOME`, not in the
  capsule, so the seal does not cover it.

## Turning it off and rolling back

NovaFabric contacts MLflow only when you call one of the functions above, or run
`nova evidence completeness` with `--mlflow-run`. To stop, stop calling them. For trace import, unset
the variables [listed there](#importing-mlflow-traces-over-otlp) where the traced program runs.
Capture and verification do not need `mlflow`, so you can uninstall it.

What was already written stays until you remove it:

| Written by | How to take it back |
|---|---|
| `link_run` | Delete the tags `novafabric.capsule.digest` and `novafabric.capsule.run_id` with `MlflowClient.delete_tag`. A later link writes them again |
| `publish_run` | `MlflowClient.delete_run`, **only for a run that `publish_run` created**: `already_published` can name your own run that `link_run` tagged. While MLflow keeps the deleted run, `publish_run` answers `run_deleted` and creates nothing |
| `export_to_mlflow` | `MlflowClient.delete_traces`, with the id shown below. Exporting again creates the trace again |
| `import_feedback` | No function removes a score line. Correct a score with [`nova score submit --supersedes`](../cli-reference.md#nova-score-submit-experimental-adr-0119) |
| `record_registered_model` | It changes `capsule.yaml`, and no function takes that back. Copy the capsule first if you may need it as it was |
| `attest_model_version`, saved receipts | Your own files; delete them as you see fit |

The deletions are MLflow's own calls, described in its
[client reference](https://mlflow.org/docs/latest/api_reference/python_api/mlflow.client.html).
NovaFabric does not make them, and the live check does not try them. The MLflow trace id of an export
is `tr-` and the trace id of the request:

```python
from mlflow import MlflowClient

from novafabric.interop.otlp_export import build_trace_request

request = build_trace_request("path/to/capsule")
span = request["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
MlflowClient(tracking_uri="http://127.0.0.1:5000").delete_traces(
    experiment_id="<experiment-id>", trace_ids=["tr-" + span["traceId"]]
)
```

**Going back to an older NovaFabric:** releases before 0.124.0 reject a `scores.jsonl` that holds
[imported MLflow feedback](#importing-human-feedback), and their `link_run` takes no lock. The
"Since" column says which functions they have.

## Linking a run

**Status: experimental.** Python API only; there is no `nova` command for it.

Given an MLflow run, find the local evidence for it. `link_run` records which Run Capsule belongs
to which MLflow run, and can optionally write that reference onto the run as two tags.
For jobs that had no tracking server while they ran, see
[publishing offline runs later](#publishing-offline-runs-later).
To see a run's calls in MLflow tracing, see [trace export](#exporting-a-capsule-over-otlp).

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
`link_run` and `check_link` follow no [redirect](#redirects-are-not-followed) and refuse
Databricks.
*Since v0.124.0.* A `tracking_uri` that MLflow rejects, such as one without `http://`, raises
`MlflowLinkError`, here and in the functions below that take one; `lookup_run` reports it in `status`.

While the server cannot be reached, MLflow's client tries again for some minutes before a function
here returns. `MLFLOW_HTTP_REQUEST_MAX_RETRIES` and `MLFLOW_HTTP_REQUEST_TIMEOUT` bound that.

To see these calls without an MLflow server, run the
[offline demo](../../examples/mlflow-demo/README.md). It uses a simulated MLflow, as does
[from a failing trace to a replayed fix](../../examples/mlflow-trace-to-fix/README.md).

### What leaves the machine

For `link_run`, only two tags: `novafabric.capsule.digest` and `novafabric.capsule.run_id`. No capsule files,
prompts, outputs, paths or signatures are sent. The capsule is never modified, and a capsule
whose seal does not verify is refused.

### Status values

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
| `link_in_progress` | Another link to this MLflow run holds the lock. Nothing was read or written. Link again later. *Since v0.124.0.* |
| `lock_unavailable` | The lock could not be taken, so nothing was read or written. *Since v0.124.0.* |

### Two links at once

*Since v0.124.0.* MLflow cannot set a tag only if it is absent, so `link_run` with `dry_run=False` holds
an exclusive `flock` on `.<MLflow run id>.mlflow-link.lock`, in the directory that contains the
capsule, while it reads the run and writes it. The empty lock file stays. Do not delete it while
anything may be linking. It covers links of capsules in that one directory only; links made from
other directories, or with other tools, can still race. The filesystem limits are those of
[two publishers at once](#two-publishers-at-once). Where the lock cannot be taken, for example in a
read-only capsule store, no tag is written. **The guarantee covers POSIX systems only:** Windows has
no `flock`, so tags are written without a lock and two links can race.

### Checking a link later

`check_link(receipt, capsule, client=...)` says whether the capsule still has the recorded digest
and whether the tags `matches`, `differs` or are `missing`.

### Checking a linked run from a coding agent

**Status: experimental.** The steps below follow from the tools' documented results. They have not
been tried with an MLflow MCP server.

A coding agent that can read MLflow runs can also check the linked capsule through the read-only
[MCP evidence server](mcp-evidence-server.md), started with the capsule store as its `--scope`:

1. Read the tag `novafabric.capsule.run_id` of the MLflow run.
2. Call `list_capsules`, then `get_capsule_summary` until its `fields.run_id` equals the tag.
3. Call `verify_capsule` for that capsule and report `valid` together with `errors`.

The evidence server never contacts MLflow and writes nothing. None of its tools returns the digest
in the `novafabric.capsule.digest` tag, so these steps do not compare it: use `check_link` above for
that. The `sealed_manifest_digest` the server returns is
[a different value](mcp-evidence-server.md#the-digest-to-quote). A valid capsule does not show that the MLflow run is the execution it recorded.

### Limits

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
[Job scripts for an array and for a requeued job](../../examples/hpc-slurm-job/README.md#a-job-array)
are in the Slurm example.

The publishing host needs to read the capsules and needs both packages, which the compute nodes do
not: `pip install novafabric mlflow`. The experiment must exist, and its numeric id is what you pass:

```bash
MLFLOW_TRACKING_URI=http://127.0.0.1:5000 mlflow experiments create --experiment-name offline-jobs
```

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
| `novafabric.capsule.global_run_id`, `novafabric.capsule.parent_run_id` | Ids shared by the capsules of a distributed job | Recorded in the capsule. `nova capture` does not record them, see below |
| `novafabric.capsule.rank` | Worker rank | Recorded in the capsule. `nova capture` does not record it, see below |
| `novafabric.slurm.job_id`, `.array_job_id`, `.array_task_id` | SLURM numbers | Recorded in the capsule |
| `novafabric.slurm.restart_count` | How often SLURM had restarted the job. Attempts of a requeued job share the job id and differ here | Recorded in the capsule. A first attempt has no such tag |

**Ranks.** Only the prototype [distributed writer](../architecture/run-capsule.md#parent-and-child-capsules-prototype)
records a rank, a `global_run_id` and a distributed job's `parent_run_id`. `nova capture` does not,
even with `NOVAFABRIC_RANK` and the other variables set: its capsules, one for each rank, share the
SLURM job id, and neither they nor their MLflow runs say which rank they are.

No prompts, responses, environment, command line, file paths, host names, partition or cluster
names, metrics or timings are sent. A value that does not look like an identifier is left out. The
capsule is not modified, and the receipt is returned to you rather than written anywhere.

*Since v0.124.0.* MLflow 3.19.0 reports usage to the MLflow project when a run is created, and
prints the run's address, with the login if the `tracking_uri` holds one, when a run ends.
`publish_run` turns both off while it writes the run, for the whole process, and then puts your
settings back. To turn MLflow's usage reporting off everywhere, set
`MLFLOW_DISABLE_TELEMETRY=true`.

The MLflow run is closed as `FINISHED`. That is the state of the published record, **not the
outcome of the job**: the outcome stays in the capsule.

### Status values

| `status` | Meaning |
|---|---|
| `local_only` | No destination given; `tags` is the preview. |
| `dry_run` | No run exists for this capsule; one would be created. |
| `published` | Run created and its tags read back. |
| `already_published` | The experiment already has a run for this capsule, including one tagged by `link_run`. `matching_runs` (since v0.124.0) says how many; with more than one, `mlflow_run_id` is only one of them. |
| `conflict` | A run has this capsule run id and a different digest. Nothing is written. Sealing a capsule after publishing it causes this, see below. |
| `run_deleted` | The run for this capsule was deleted. It is not created again. |
| `run_unavailable` | The experiment could not be searched, so nothing was created. |
| `publish_in_progress` | Another publisher holds the lock for this capsule run id. Nothing was looked up or written. Publish again later. |
| `lock_unavailable` | The lock could not be taken, so nothing was looked up or written. See below. |
| `write_failed` | The run could not be created, or the answer was lost. Publishing again is safe if the server keeps tags, see below. |
| `terminate_failed` | Created but not closed. Publishing again closes it. Look at the run first, see below. |
| `readback_failed`, `readback_mismatch` | Created, but not confirmed. Look at the run before publishing again, see below. |

### Redirects are not followed

`publish_run`, `link_run`, `check_link`, `lookup_run`, `import_feedback`, `score_receipt` and
`check_score_receipt` tell MLflow's HTTP client to follow no redirect while they call the server, and
so do `compare_run` and the [model registry calls](mlflow-registry.md). So what that client sends,
such as your MLflow credential, a netrc login, the workspace name or the tags, does not reach the
target of a redirect. This covers the client these functions make for an `http://` or `https://`
`tracking_uri`, and an `mlflow.tracking.MlflowClient` you pass for such an address. A client of your
own, or a tracking store plugin, that sends requests by other means is not covered.

What you see when the server, or a proxy in front of it, answers with a redirect:

| Where the 3xx answer comes | Result |
|---|---|
| To a call that reads or writes a run, in `publish_run` or `link_run`, dry runs included | `MlflowLinkError`, which names the HTTP status. It also says what was already written |
| The same, with a JSON body | A failure status: MLflow 3.19.0 does not report the HTTP status of such an answer |
| To MLflow's check of the server, made when `MLFLOW_WORKSPACE` is set | A failure status, such as `run_unavailable` |
| To a proxy's `CONNECT` request, on the way to an `https://` server | A failure status, such as `run_unavailable` |
| To `check_link` | `tag_state` is `unavailable` |
| To `lookup_run` | `status` is `unavailable` |
| To `import_feedback`, `score_receipt` or `check_score_receipt` | `MlflowLinkError`, which does not name the HTTP status. Nothing is written |

A common cause is a proxy that redirects `http://` to `https://`. Give the final address as
`tracking_uri`, for example `https://mlflow.example.org` instead of `http://mlflow.example.org`.
MLflow sends its first request to the address you give, so with `http://` that request has already
crossed the network unencrypted when the redirect arrives.

**Databricks is refused.** `publish_run` and `link_run` raise `MlflowLinkError` for a `databricks`
or `databricks://profile` tracking URI, dry runs included, and both, as well as `check_link`, do so for a
client whose `tracking_uri` is one: MLflow can send those requests with the Databricks SDK, which may follow
redirects whatever NovaFabric sets. These functions have not been tested against Databricks.
`compare_run` (`--mlflow-run`) and the [model registry calls](mlflow-registry.md) refuse it too, and
so do `import_feedback`, `score_receipt` and `check_score_receipt`; `lookup_run` asks nothing and
answers `unavailable`.
**A wrapper around a client is recognised only if it has that `tracking_uri` attribute.** Do not
pass a Databricks client in a wrapper without it: redirects may then be followed.

While they call the server, these functions set `MLFLOW_ALLOW_HTTP_REDIRECTS=false` and
`MLFLOW_ENABLE_ASYNC_LOGGING=false` for the whole process, and then put your settings back. So
`link_run` writes its tags before it returns even if you turned asynchronous logging on, and MLflow
calls that other threads make meanwhile follow no redirect and are not queued by default.

**Seal before you publish.** The digest covers every file in the capsule except `scores.jsonl`
and `comments.jsonl`, the seal included. Sealing a published capsule changes its digest, so the
next publish answers `conflict` and the run keeps the earlier digest.

**Check the run first** after `terminate_failed`, `readback_failed` or `readback_mismatch`. A
published run is found again by its tags only. If the server did not keep them, publishing again
creates a second run. The first two statuses are returned before the tags are read back, and so is
`write_failed` when the answer to the create was lost.

`publish_run` refuses, by raising `MlflowLinkError`, a capsule that is still `RUNNING` or whose
seal does not verify.

### Two publishers at once

MLflow has no unique constraint, so `publish_run` with `dry_run=False` holds an exclusive `flock`
on `.<capsule run id>.mlflow-publish.lock`, in the directory that contains the capsule, while it
looks the run up and writes it. A second publisher does not wait; it gets `publish_in_progress`.
The empty lock file stays. Do not delete it while anything may be publishing.

The guarantee is only as good as `flock` on the filesystem that holds that directory:

| Filesystem | One run per capsule when publishers race |
|---|---|
| Local Linux filesystem, one host | Yes. Checked with two processes. |
| NFS (Linux client 2.6.12 or later, server with locking) | Expected across hosts, from [flock(2)](https://man7.org/linux/man-pages/man2/flock.2.html). Not tested by us. |
| NFS mounted with `nolock` or `local_lock=flock` / `all` | One host only ([nfs(5)](https://man7.org/linux/man-pages/man5/nfs.5.html)). |
| Lustre mounted with `flock` | Expected across hosts. Not tested by us. |
| Lustre mounted with `localflock` | One host only. |
| Lustre mounted with `noflock` | Nothing is published: `lock_unavailable`. |
| GPFS, BeeGFS, CephFS, SMB and others | Not tested; do not rely on it. Check how your mount treats `flock`. |

The lock does not cover publishers that use copies of the capsule in different directories: run one
publisher for those. `publish_run` also answers `lock_unavailable`, and publishes nothing, when it
cannot create or open the lock file for writing, for example in a read-only capsule store or one
shared with another user whose lock file you cannot write. **The guarantee covers POSIX systems
only:** on Windows it publishes without a lock, so two publishers can create two runs.

### Limits

- Each capsule becomes its own run, so every rank and retry that wrote a capsule appears
  separately. They are not nested under an MLflow parent run.
- As above, MLflow tags are mutable pointers, not evidence.

## Importing human feedback

**Status: experimental.** Python API only; there is no `nova` command for it.

`import_feedback` reads the assessments of one MLflow trace and records each **human feedback** as a
score on a capsule you name. It only reads from MLflow. Feedback of
[model judges and code](#model-judges-and-code) is imported only when you ask for it.

```python
from novafabric.interop.mlflow_feedback import import_feedback

receipt = import_feedback(
    "path/to/capsule", "<mlflow-trace-id>", tracking_uri="http://127.0.0.1:5000"
)
for item in receipt.items:
    print(item.assessment_id, item.status, item.score_id)
```

### What is kept

| From MLflow | Default | `NOVA_CAPTURE_LEVEL=forensic` or `air_gapped` |
|---|---|---|
| Human reviewer (`source_id`) | keyed digest | text, secrets redacted |
| Name of a model judge or of code (`source_id`) | as is, secrets redacted | as is, secrets redacted |
| Text value | keyed digest | text, secrets redacted |
| Reviewer role, if the assessment states one | keyed digest | text, secrets redacted |
| Rationale (in the receipt only) | keyed digest | text, secrets redacted |
| Boolean or number value | as is | as is |
| Feedback name | as is, secrets redacted | as is, secrets redacted |

The import reads no consent record, and no [consent receipt](../cli-reference.md#nova-consent-record--withdraw--show--verify--attest--verify-attestation-experimental-adr-0150-p3)
on the capsule, present, missing or unreadable, changes what is kept: only the capture level does.

The level is the one in effect when you import. The digests use this installation's content-digest
key, which is created on first use. Redaction matches known secret formats, not personal data.

### Status values

| `status` | Meaning |
|---|---|
| `imported`, `already_imported` | Recorded now, or recorded before. |
| `revised` | The value or the role was changed in MLflow. The new one is recorded and supersedes the earlier one, which stays in the log. |
| `conflict` | The assessment differs from what was recorded, and no correction can be recorded: it was renamed, somebody corrected the score in NovaFabric, or a text cannot be compared because the capture level or the digest key is another one. Nothing is changed, and the earlier score still counts. |
| `rejected` | A score config with this name does not allow the value. A digest of a text value counts as a value. |
| `digest_unavailable` | The content-digest key cannot be used, so nothing was recorded. |
| `skipped_not_human` | An expectation, or feedback from a source you did not ask for. |
| `skipped_unsupported_value` | An error, an empty value, a list or a mapping. If a score was recorded for it before, that score is withdrawn. |
| `skipped_overridden` | Overridden in MLflow by feedback from a source you did not ask for, or by one that was imported before this one. |
| `skipped_no_id` | No usable assessment id. |
| `withdrawn` | Imported before, now deleted or invalid in MLflow. A withdrawal record was added. |
| `reinstated` | Withdrawn or replaced before, valid in MLflow again. Recorded anew. |

An override of an imported feedback is recorded as a correction that supersedes it. Feedback of several
reviewers that differs is kept as several scores: the import averages and chooses nothing.

Commands that compare runs do average. `nova drift collect` takes the mean of all scores of one name in
a run, and `nova trend --metric score:<name>` the mean over a time bucket.

**Status: experimental.** Both now say what the mean hides. So do `nova query` and `nova view run` when
they aggregate `score[<name>]`, the console's query panel and dashboard widgets, and
`nova diff --significance` and the `nova promote` significance gate, which count each score as one
trial:

- scores of one name that **differ on the same subject**, with the number of cases;
- the number of **imported human scores**, because nothing shows that a person gave them.

The note goes to stderr. A trend report carries it in `warnings`; the query JSON, the console's query
and widget answers, and the documents of `nova drift collect --json` carry it in `score_caveats`.
`nova drift detect` and `nova drift silent-failure` print the note of a document they are given. It
names the metric and counts, never a reviewer or a value, and no number or exit code changes.

`nova experiment compare` (and `nova experiment run` with a baseline) says how many of the compared
scores were imported human scores; an item has one score per metric, so nothing is averaged there. The
console says the same in the warnings of its experiment comparison and of its score list. `nova eval
score list` shows each score and marks an imported one, and so does the page of `nova export html`,
which also says how many imported human scores it shows. This was tried with a stand-in MLflow client
and synthetic feedback only.

### Reviewer role

**Status: experimental.** MLflow has no role field for a reviewer. Put the role in the assessment's
metadata under `reviewer_role`, or name your own entry with `import_feedback(..., role_key="job")`.
Without it, no role is recorded. A role added, changed or removed later is `revised`.

To check a recorded role without seeing who reviewed, ask whether it is the one you expect:

```python
from novafabric.eval.scores import read_scores
from novafabric.interop.mlflow_feedback import reviewer_role_matches

for score in read_scores("path/to/capsule/scores.jsonl"):
    print(score.score_id, reviewer_role_matches(score, "clinician"))
```

`True` or `False` compares the role with the recorded text or keyed digest. `None` means it cannot be
known: no role is recorded, the score is not from MLflow, or the digest was made with another key, so
only the installation that imported can check a digest. `True` shows that MLflow stated this role at
import, not that the reviewer held it. For a sealed capsule, whose scores are in the score store,
`novafabric.eval.score_store.capsule_scores(path)` returns them.

### Model judges and code

**Status: experimental.** To import feedback of a model judge or of code as well, name the sources:

```python
import_feedback(
    "path/to/capsule", "<mlflow-trace-id>", tracking_uri="http://127.0.0.1:5000",
    sources=("human", "judge", "code"),
)
```

The score's `source` says `human`, `judge` or `code`, as MLflow states it. An imported judge is not
calibrated, and its version is not known; a [score receipt](#score-provenance-receipts) can carry
the version you declare. A human who overrides a judge in MLflow supersedes the judge's score. Changes to a
source you do not name are not recorded, except that a deleted or invalid feedback is withdrawn.

### Withdrawals

**Status: experimental.** MLflow is read only when you import, so import the trace again to record a
withdrawal. A feedback from an earlier import of this trace that is now deleted, or invalid with no
imported override in its place, gets a new line with `"withdrawn": true` that supersedes it. The
earlier line is not changed. Neither line counts in aggregates, reports or gates; `nova eval score list`
shows both. `nova experiment` comparisons refuse an item whose recorded score was withdrawn. The
record's time is the import time: it does not say when, or by whom, it was withdrawn in MLflow.
A correction you made yourself with `--supersedes` is not withdrawn.

Older NovaFabric versions reject a `scores.jsonl` that holds `reviewer_role`, `external_ref` or
`withdrawn`, which every MLflow import now writes.

### Limits

- MLflow does not say that the trace and the capsule describe the same execution; you assert it.
- A score is not signed by the reviewer, and an imported review is a claim read from MLflow, not
  proof of who reviewed what: a program that can write to the server can call itself human. For
  signed human review use `nova annotate`. The promotion dossier shows an imported review as
  imported and does not count it as a recorded one.
- The live check covers `revised` for an edited value and the import of a model judge. A changed
  reviewer role and feedback from code were tested with a stand-in client only.
- Changes between two imports are not seen; only the state at each import is recorded.
- The span an assessment is on is not recorded: every score is on the whole capsule.
- The receipt is returned to you and written nowhere. A rationale edited in MLflow after the first
  import is not detected.
- Expectations are not imported.

## Checking that a run ID exists

**Status: experimental.** Python API only; there is no `nova` command for it.

```python
from novafabric.adapters.mlflow import lookup_run

result = lookup_run("<mlflow-run-id>", tracking_uri="http://127.0.0.1:5000")
print(result.status, result.exists)
```

`exists` is `True` or `False` only when the tracking server answered about that run; otherwise it
is `None`. Without a `tracking_uri` (or a `client`) nothing is looked up, and
`MLFLOW_TRACKING_URI` is not read. Capture and import never call this.

| `status` | `exists` | Meaning |
|---|---|---|
| `found` | `True` | The server returned this run. A deleted run is also returned. |
| `not_found` | `False` | The server says it has no such run, as far as this caller and server can see. |
| `not_checked` | `None` | No destination given. |
| `invalid_run_id` | `None` | The text is not a usable run ID; nothing was sent. |
| `client_missing` | `None` | `mlflow` is not installed. |
| `unauthorized`, `forbidden` | `None` | Refused with 401 or 403. |
| `timeout`, `unreachable` | `None` | No answer in time, or the host could not be resolved or connected to. |
| `unavailable` | `None` | Any other failure, including a redirect, a 404 for the endpoint itself and a SQLite file that does not exist. Also a Databricks address, which is not asked. |
| `identity_mismatch` | `None` | The server returned a different run. |

The result and the log line hold no tracking URI, credential or error text. MLflow decides how
long to wait and how often to retry; set `MLFLOW_HTTP_REQUEST_TIMEOUT` and
`MLFLOW_HTTP_REQUEST_MAX_RETRIES` to bound it.

`novafabric.adapters.validate_run_id` is unchanged and always returns `None`.

## Exporting a capsule over OTLP

**Status: experimental.** Checked against an MLflow 3.19.0 server.

`export_to_mlflow` sends one capsule's model and tool calls to an MLflow experiment as a trace.
Nothing is sent unless you call it, there is no default URL, and `mlflow` is not needed on the
sending side.

```python
from novafabric.interop.mlflow_otlp import export_to_mlflow

result = export_to_mlflow(
    "path/to/capsule",
    "http://127.0.0.1:5000/v1/traces",  # the full URL; nothing is appended
    experiment_id="<experiment-id>",
)
print(result.status, result.spans_sent, result.rejected_spans)
```

This makes a trace, not an MLflow run, and sets none of the tags above. MLflow documents its
[OTLP endpoint](https://mlflow.org/docs/latest/genai/tracing/opentelemetry/ingest/). `export_to_mlflow`
is the generic `export_capsule` plus the `x-mlflow-experiment-id` header.

Pass authentication in `headers=`. The request, what it leaves out (all prompts, responses, tool
arguments and results, at every capture level), the refusals and the `status` values are those of
the [OTLP exporter](langfuse.md#what-leaves-the-machine).

A span whose time the capsule does not record, or records in a form OTLP cannot carry, is sent
without it, and `result.untimed_spans` counts those spans. That count is fixture-tested only; how
MLflow shows such a span was not checked.

- The request is OTLP/HTTP **JSON** by default. In MLflow's source as read on 2026-12-23, 3.19.0
  accepts it and 3.6.0 accepts protobuf only, so it answers `rejected` (HTTP 400). Which release in
  between added JSON was not checked. For such a server, `encoding="protobuf"`
  ([details](langfuse.md#protobuf-instead-of-json-experimental)) is meant to work; it was not run
  against any MLflow version. MLflow also needs a SQL backend store for OTLP traces.
- MLflow 3.19.0 does not report partial success: it accepts or fails the whole request. A receiver
  that does report it gives `status="partial"` with `rejected_spans`.
- MLflow 3.19.0 stores a trace that is sent twice once, because the ids are the same. NovaFabric
  does not detect that it was sent before.
- Not done: the trace is not read back and no export receipt is written. The
  [delivery queue](langfuse.md#retry-queue-and-receipt) writes one, and takes the same URL and an
  `x-mlflow-experiment-id` header.

## Judge cost

In this integration NovaFabric never registers, starts or calls a judge. `import_feedback`,
`score_receipt` and `check_score_receipt` make one kind of call to MLflow, `get_trace`, which reads what
is already there.

MLflow's [automatic evaluation](https://mlflow.org/docs/latest/genai/eval-monitor/automatic-evaluations/)
runs LLM judges inside the MLflow server, and those model calls cost money. Nothing is judged this way
until you turn it on in MLflow, where you also set the sample rate and the filter, and you pay for the
model calls. NovaFabric cannot limit that cost.

## Recording the prompt version a run loaded

**Status: experimental.** Python API only; new in 0.129.0. The
[live check](../../integrations/mlflow/README.md) ran it against MLflow 3.19.0.

A run that loads a prompt from the MLflow Prompt Registry leaves nothing in the capsule by itself.
Add one call where the prompt is loaded:

```python
from novafabric.capture import record

prompt = mlflow.genai.load_prompt("prompts:/triage@production")
record.external_prompt(prompt, requested_ref="prompts:/triage@production")
```

The capsule keeps the name, the version of that object, the alias you asked for and a SHA-256 of the
template, never the template. It is what your application reported; NovaFabric opens no connection to
MLflow. The fields, limits and refusals are in the
[Python API](../python-api.md#recordexternal_promptprompt--requested_ref-registrynone).

## Score provenance receipts

**Status: experimental.** Python API only; there is no `nova` command for it.

`score_receipt` records which scores one MLflow trace had, next to the digest of a capsule you name.
`check_score_receipt` reads the trace again later. Both only read; the capsule is not modified.

```python
from novafabric.interop.mlflow_scores import check_score_receipt, score_receipt

receipt = score_receipt(
    "path/to/capsule",
    "<mlflow-trace-id>",
    tracking_uri="http://127.0.0.1:5000",
    scorer_versions={"correct": "v3"},  # what you ran; omitted means "unknown"
    dataset_revision="<revision>",
)
print(check_score_receipt(receipt, tracking_uri="http://127.0.0.1:5000").state)
```

- MLflow feedback records no scorer version, dataset or split. They are what you declare, or
  `unknown`. A source left at MLflow's `default` is an `unknown` scorer.
- Every score has the grade `imported_unverified`. A model judge is not calibrated by being imported.
- A score with no span id is a trace-level score; a span is never inferred.
- Booleans and numbers are kept. Text values and human reviewers are kept as keyed digests at every
  capture level; rationales only count towards the change check. Expectations are not included.
- The check returns `current`, `stale` (changed, missing or added scores) or `unverifiable` (for
  example, another installation's digest key). It never updates the receipt.
- Each score also keeps the creation and last update time MLflow reports. These receipts have
  `schema_version` `0.2.0` (new in 0.129.0): this version reads `0.1.0` receipts too, which have no
  times, and an older NovaFabric refuses a `0.2.0` receipt.
- The receipt is unsigned and returned to you, not written anywhere. It does not show that the trace
  and the capsule describe the same execution.
- `scored_after=<time with a UTC offset>` makes no receipt (`MlflowLinkError`) if a valid feedback of the
  trace was created before that time or has no creation time. A later edit does not make it new. The
  time is whatever the writer of the score gave MLflow, and the receipt does not record the check.

## Regression alarm over saved receipts

**Status: experimental.** Python API only; there is no `nova` command for it.

`score_window` reads [score receipts](#score-provenance-receipts) you saved, next to the local
capsules they name, and `window_alarm` passes the result to the alarm behind `nova assure-alarm`.
Neither contacts MLflow, needs `mlflow`, or writes anything. You run it; nothing is monitored or
scheduled.

```python
from pathlib import Path

from novafabric.interop.mlflow_outcomes import WindowSelection, score_window, window_alarm
from novafabric.interop.mlflow_scores import ScoreReceipt

receipts = [ScoreReceipt.model_validate_json(p.read_text()) for p in Path("receipts").glob("*.json")]
window = score_window(
    ["capsules/run-1", "capsules/run-2"],  # every run that should have a score, oldest first
    receipts,
    name="correct",
    scorer_version="v3",
    selection=WindowSelection(
        rule="every run of 2026-12-24", candidates=3, left_out={"cancelled by the user": 1}
    ),
)
print(window.expected, window.unknown, [(run.capsule, run.reason) for run in window.runs])
alarm = window_alarm(window, baseline_outcomes=[1] * 50)
print(alarm.verdict.value, alarm.population)
```

A run passes only if its capsule still has the receipt's digest, the newest receipt of every trace
has the score, and every such score is `true` at your `scorer_version`. A `false` at that version
fails the run. Anything else is **unknown**, with the first reason found: `capsule_unusable`,
`replay_mode_unsupported` (the capsule of a replay in another mode than `mocked`),
`no_receipt`, `capsule_changed`, `old_receipt` (older than `not_before`), `trace_reused`, `no_score`,
`scorer_version_mismatch`, `scorer_error` or `not_boolean`. A run that would pass can still be
`recording_reused`.

One trace stands for one run. If the receipts you pass put a trace under two capsule runs, listed or
not, neither run can pass (`trace_reused`); a failure on it still counts for each. A receipt you do not
pass cannot be seen.

One recording stands for one pass. A mocked replay serves the recorded model responses again, so
twenty replays of one run are not twenty observations. If you list a run together with its replay, or
several replays of one run, none of them can pass (`recording_reused`); a failure still counts. List one
run per recorded run. This follows `replay_of_run_id` through the capsules you list, so a chain through
a replay you did not list is not seen.

Unknown runs are left out of the outcomes. Observed failures can still fire the alarm, but with any
unknown run the verdict is never `no-regression`, and with no outcome it is `inconclusive`.
Feeding `window.outcomes` to `nova assure-alarm` yourself loses that protection.

**How the runs were chosen** is part of the result. `selection` is your own statement: the rule, how
many candidates there were, and how many were left out for each reason. The numbers must add up to
the runs you list, or the call is refused; nothing else in it is checked. `scored_not_listed` is
counted by NovaFabric: runs that have this score in the receipts you passed but are not in your list.
The alarm repeats both in `population`, where a selection you did not state is `unknown`. Neither
changes the verdict, so read them with it.

Limits:

- A receipt is unsigned and its scores are `imported_unverified`; the alarm is no stronger.
- MLflow is not asked again. Use `check_score_receipt` first if a score may have changed since.
- `not_before` compares when the receipt was taken, not when the score was made. A receipt taken today
  of an old score passes it: to refuse old scores, pass `scored_after` to `score_receipt`.
- Boolean scores only; no threshold is applied to numbers. The scorer identity, dataset, revision
  and split in the receipts are not compared.
- The population is the capsules you list. A run that left no capsule is not counted.
- Not detected: runs chosen after their scores were seen, if you also leave out their receipts; a
  feedback loop, where the scored outputs come from examples or prompts that earlier scores selected;
  and stale context, where an answer passes although it was built on an outdated retrieved document.

## Drift trigger over saved receipts

**Status: experimental.** Python API only; there is no `nova` command. New in 0.129.0. The
[live check](../../integrations/mlflow/README.md) ran it against MLflow 3.19.0.

`evaluate_trigger` answers one question from files you already have: should you run the offline
assurance checks now? It reads [score receipts](#score-provenance-receipts) you saved, the capsules
of the runs that should have been scored, a [pinned baseline](../cli-reference.md#nova-assure-baseline-pin-experimental-adr-0147) and a policy you
write. It runs once, when you call it: no loop, no schedule, no connection to MLflow, no process and
no model call. It changes no capsule.

```python
from datetime import datetime, timezone

from novafabric.assure.baseline import BaselinePin
from novafabric.interop.mlflow_outcomes import WindowSelection
from novafabric.interop.mlflow_trigger import (
    TriggerPolicy, evaluate_trigger, write_trigger_report,
)

policy = TriggerPolicy(
    score_name="correct", scorer_version="v3", source_type="CODE", scorer="exact-match",
    max_score_age_seconds=7 * 86400, as_of=datetime.now(timezone.utc),
    baseline_id="golden-1", baseline_outcomes=[1] * 20, min_evaluated=20,
)
pin = BaselinePin.model_validate_json(open("golden-1.json").read())
report = evaluate_trigger(
    capsules, receipts, policy,              # every run that should have a score, oldest first
    baseline_pin=pin,
    baseline_capsules={"<pinned-run-id>": "<its capsule folder>"},
    selection=WindowSelection(rule="every run of the day", candidates=len(capsules)),
)
write_trigger_report(report, "trigger.json")  # a new file, never inside a capsule
```

| `state` | When |
|---|---|
| `triggered` | The regression alarm fired on the runs that have an outcome, whatever else is unknown. `plan` lists checks you may run; none is run |
| `quiet` | No regression shown in the listed runs: every one evaluated, at least `min_evaluated`, the selection stated and no scored run left out |
| `insufficient_evidence` | Anything else; `reasons` says what |

**No state means passed or healthy.** A score counts only if it has the policy's `source_type` and
`scorer`, the declared `scorer_version`, and a creation time that is not older than
`max_score_age_seconds` at `as_of` and not later than `as_of` or the receipt. Otherwise the run is
unknown (`source_mismatch`, `no_score_time`, `old_score`, `future_score`, or one of the window's
own reasons). The age is counted from creation, so editing a score does not make it new. A receipt
saved before score times existed (`schema_version` `0.1.0`) has an unknown age: save it again.

The report states what was `checked` and what was `not_checked`, and per run how the trace is tied
to it: `derived` (the id an export of the run has), `recorded` (the capsule's own call records name
it) or `asserted` (only the receipt says so). Pass the previous report as `previous=` to get
`insufficient_evidence` (`no_new_evidence`) when it already evaluated the same scores; `trigger_id`
is the same for the same policy and scores. A score that arrived late or changed counts as new, and
so does a run the previous report had no outcome for, such as one whose receipt you saved again.

Limits: at most 10,000 runs, 10,000 receipts, 100,000 scores and 64 MiB of receipts. Receipts are
unsigned (`authenticity: unauthenticated`), and every value, source and time in them is what
whoever can write to the MLflow server said. A forged or altered receipt can start a check or hide
one. The alarm reads newest first, so an older burst of failures can go unweighed: read
`coverage.failed` beside any verdict. Evaluating overlapping windows again and again raises the
chance of a false alarm above that of one evaluation. NovaFabric starts no judge and cannot limit
[what MLflow's judges cost](#judge-cost).

## Importing MLflow traces over OTLP

**Status: experimental.** Checked with the OTLP exporter of MLflow 3.19.0, over HTTP with protobuf.
The tests use two requests recorded from it.

`nova serve` accepts OTLP traces at `/api/otlp/v1/traces`, and imports only spans that carry
`gen_ai.*` attributes. MLflow writes `mlflow.*` attributes unless you ask for the GenAI ones. Where the traced program
runs, install MLflow's exporter, `pip install opentelemetry-exporter-otlp-proto-http`; without it
MLflow 3.19.0 sent nothing and printed no error. Then set:

| Variable | Value |
|---|---|
| `MLFLOW_ENABLE_OTEL_GENAI_SEMCONV` | `true` |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | the full URL of `/api/otlp/v1/traces` |
| `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL` | `http/protobuf` (the server needs the `otlp` extra) |
| `MLFLOW_TRACE_ENABLE_OTLP_DUAL_EXPORT` | `true` to keep the trace in MLflow as well |

Without the first variable there is no `gen_ai.*` attribute, so no capsule is written and the
response says `no OTel GenAI spans in payload`. The answer is still a `200`, and it carries the OTLP
field `partialSuccess`, but the OpenTelemetry Python exporter that MLflow uses does not read it. Look
for the server's `0 of N spans imported` log line (experimental). NovaFabric does not turn
`mlflow.*` attributes into model calls. With it, chain, retriever and untyped spans are counted as skipped: they
carry an operation name but are neither a model call nor a tool call. A capsule imported this
way is what MLflow reported, not a capture of the run.

The model and tool records of such an import are **partial**: MLflow's spans do not give every
field, and ingest does not invent one. See
[imported records](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental) for what the
record schemas allow on an imported record (experimental).

Also set `OTEL_EXPORTER_OTLP_TRACES_HEADERS` to `Authorization=Bearer%20<nova-serve-token>`. MLflow documents
[exporting its traces over OTLP](https://mlflow.org/docs/latest/genai/tracing/opentelemetry/export/).

- Setting an OTLP endpoint stops MLflow sending the trace to its own server unless you also set
  `MLFLOW_TRACE_ENABLE_OTLP_DUAL_EXPORT=true`.
- This captures traces as they are produced. There is no import of traces MLflow already holds.
- A request over 16 MiB is refused with `413` and nothing of it is imported. With gzip, the limit applies to
  the unpacked size too.
- An imported capsule is a record of what was exported, not a NovaFabric capture, and cannot be
  assumed replayable. What is kept of message content is described in the
  [user guide](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental).

### Which trace a capsule came from

**Status: experimental.** Each model and tool call that MLflow sent keeps the id of its MLflow trace, in
`extensions["io.novafabric.mlflow"]` of `model-calls.jsonl` and `tool-calls.jsonl`:

```json
{"trace_id": "tr-0af7651916cd43dd8448eb211c80319c"}
```

`mlflow.get_trace(trace_id)` opens it, if MLflow holds the trace as well: see
`MLFLOW_TRACE_ENABLE_OTLP_DUAL_EXPORT` above. This lists the capsules of every trace. It skips a line
that a stopped writer cut off, and says how many it skipped: such a call may belong to any trace.

```python
import json
from collections import defaultdict
from pathlib import Path

capsules = defaultdict(set)
skipped = 0
for manifest in Path("CAPSULE_DIRECTORY").glob("*/capsule.yaml"):
    for calls in manifest.parent.glob("*-calls.jsonl"):
        for line in calls.read_bytes().splitlines():
            try:
                call = json.loads(line)
            except ValueError:
                skipped += 1
                continue
            kept = (call.get("extensions") or {}).get("io.novafabric.mlflow")
            if kept:
                capsules[kept["trace_id"]].add(manifest.parent.name)
for trace_id, names in capsules.items():
    print(trace_id, sorted(names))
if skipped:
    print("skipped", skipped, "unreadable lines")
```

#### What capsules and deliveries have in common

**Status: experimental.** Python API only. `correlate` reads capsules, and the receipts of
[the delivery queue](langfuse.md#retry-queue-and-receipt) if you give them, and lists what they share. It opens no
connection, writes nothing and changes no capsule. The report holds ids, request digests and counts, no
span text.

```python
from pathlib import Path

from novafabric.interop.trace_correlation import correlate

capsules = [m.parent for m in Path("CAPSULE_DIRECTORY").glob("*/capsule.yaml")]
report = correlate(capsules, deliveries=Path("RECEIPT_DIRECTORY").glob("*.json"))
for finding in report.findings:
    print(finding.code, finding.trace_id or "", *finding.capsules)
print(report.read)
```

| Finding | Meaning |
|---|---|
| `repeated_request` | Several capsules were made from the same request bytes. |
| `received_again` | The request of one capsule arrived again. No second capsule was written. |
| `same_id_unknown_scope` | Several capsules state the same trace id. They are listed, not joined: a sender chooses its ids and no capsule says who sent it. Do not add up their totals. |
| `source_id_is_export_id` | A capsule states, as its source trace id, the id that an export of another capsule carries. |
| `delivery_unknown` | A receipt does not say whether the data arrived. |
| `possibly_duplicated` | The receiver of a delivery may hold two copies. |

Source trace ids are known only for MLflow spans and for imports written with `keep_trace_ids=True`, so no
finding does not mean no relation. A capsule that cannot be read, or whose seal does not verify, is counted
in `report.read` and left out. A symbolic link, or more than 10,000 capsules or receipts, raises
`TraceCorrelationError`. No finding says that two records describe one execution, or how often a tool's
effect happened.

**More than one capsule for a trace** means that it was imported twice, or in parts. The very same request
[sent again](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental) makes no second capsule.
MLflow's exporter can group the spans differently, or use another token, and then it does. Do not add up
the calls or tokens of such capsules before you have compared them: NovaFabric neither joins them nor
warns about them.

- The id is what the sender stated, not proof that the trace exists or is unchanged in MLflow. MLflow's
  `tr-` id is made from the trace id of the export, and MLflow 3.19.0 leaves it out of an export with GenAI
  attributes, so NovaFabric makes it the same way. A trace kept in a Databricks Unity Catalog table has
  another form of id, which this does not give.
- An `experiment_id` is kept beside it if a span of the trace states one. MLflow 3.19.0 takes it out of an
  export with GenAI attributes, so expect only the trace id; that id is enough to open the trace.
- Capsules imported by earlier versions do not have the id, and it cannot be added to them.

## Finding the run or the capsule

For a capsule that was imported from a trace, see
[which trace a capsule came from](#which-trace-a-capsule-came-from).

**Status: experimental** for run IDs, manual otherwise. [`lookup_run`](#checking-that-a-run-id-exists)
says whether a run ID exists. NovaFabric has no command or function that finds the run of a capsule,
or the capsule of a run. By hand, for runs that `link_run` or `publish_run` tagged:

- **Capsule to run:** search the experiment in MLflow with
  ``tags.`novafabric.capsule.run_id` = '<capsule-run-id>'``.
- **Run to capsule:** read the two `novafabric.capsule.*` tags from the run, find the capsule with
  that run id, and confirm it with `check_link` if you kept a link receipt. A tag alone proves
  nothing, because anyone who can write to the run can change it.

For captures made by an Airflow task, the experimental
[Airflow join](../../integrations/airflow/README.md#join-to-mlflow-runs) (first ships in 0.124.0)
checks offline that saved receipts tie a task try, a capsule and an MLflow run together, for one
task or a whole DAG run.
