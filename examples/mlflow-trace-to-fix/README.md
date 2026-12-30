# From a failing MLflow trace to a replayed fix, offline

**Use this when you want to** start from an MLflow trace that somebody marked wrong, replay that run
with the old and the fixed code, and let someone else check the result offline.

**Status: experimental.** MLflow is **simulated** (in memory, from [`mlflow-demo`](../mlflow-demo/));
`run.py` does not contact an MLflow server. The [MLflow live check](../../integrations/mlflow/README.md)
runs these agents, checks and the handoff against a real one. All data is invented; there is no model, API
key or network call.

```bash
uv run python examples/mlflow-trace-to-fix/run.py /tmp/nova-trace-to-fix   # a directory that does not exist
```

The exit code is 0 only if every check in step 5 holds, for both bugs.

## What it does

1. **Record.** `nova capture` runs [`agent.py`](agent.py), which refunds an order a second time. The
   sealed capsule is linked to an MLflow run with `link_run`, and the link receipt is saved as
   `link-receipt.json`. The capsule of a correct run, linked to another MLflow run, is in the same
   store.
2. **Find.** A reviewer marked a trace of the failing run wrong. Its `mlflow.sourceRun` names the run,
   and the run's tag names the capsule. `check_link` compares the capsule and the tag with the link
   receipt, and `score_receipt` keeps the verdict next to the capsule digest, in
   `score-receipt.json`.
3. **Before.** `nova replay --mode mocked` runs the old code. The order comes from the recording, and
   the failure happens again.
4. **After.** [`agent_fixed.py`](agent_fixed.py) takes the place of `agent.py` and the same capsule is
   replayed. `nova replay` reports `fidelity: diverged`, which is right here: the output changed.
5. **Check.** [`check.py`](check.py) reads the three capsules, the two source files and the
   expectation in [`no-second-refund.schema.json`](no-second-refund.schema.json).

| Check in `report.json` | Holds when |
|---|---|
| `seals_verify` | `nova verify` accepts all three capsules |
| `both_replay_the_recorded_run` | Both are mocked replays of the recorded run |
| `only_recorded_answers` | Both replays succeeded, asked for every recorded call and made no other |
| `recorded_run_fails` | The recorded output does not meet the expectation |
| `before_repeats_the_failure` | Nor does the old code's replay, and it is `faithful` |
| `before_is_the_old_code` | The recorded run and its replay name the digest of the old source file |
| `after_is_the_new_code` | The other replay names the digest of the new one, and the two differ |
| `after_passes` | Its output meets the expectation |

**A second kind of bug.** In [`agent_error.py`](agent_error.py) the tool fails with `ValueError`, and
the agent pays the customer all the same. The replay raises the recorded error again, and
[`agent_error_fixed.py`](agent_error_fixed.py) refunds nothing. The same checks run on it, with
[`no-refund-without-order.schema.json`](no-refund-without-order.schema.json); its result is under
`tool_error` in the report. An error of a class that is not built into Python is replayed as another
class, so code that catches it by name takes another path.

If the recorded run already meets the expectation, there is no failure to fix and the check fails.

**The provenance grade.** The verdict in `score-receipt.json`, and under `trace.provenance` in the
report, has the grade `imported_unverified`: MLflow reported it, and NovaFabric did not check that it
is right or who gave it. The grade is about the verdict. That the trace belongs to the capsule rests
on the run's tag and the link receipt, neither of which is signed.

Two traces lead nowhere, and the report says so. A trace without an MLflow run has no capsule. A
capsule imported from a trace has no program to start, so `nova replay` refuses it.

## Hand it to a reviewer

`run.py` also writes `handoff.json` and `draft-pull-request.md` with [`handoff.py`](handoff.py): the
MLflow trace and run, the verdict with its grade (a text verdict by its keyed digest), the three capsules and their digests, the digests of
both source files, the expectation and both receipts, the eight checks and what they do not show.
Each reference is taken from the file it names. It refuses a capsule that the receipts do not name.
The status is `ready_for_human_review` only when every check holds; `no_failure_reproduced` says that
the recorded run already met the expectation, so the verdict that marked it may be wrong.

```bash
uv run python examples/mlflow-trace-to-fix/handoff.py /tmp/nova-trace-to-fix \
  --issue <mlflow-issue-id> --base <commit> --head <commit>   # all three are yours, and optional
uv run python examples/mlflow-trace-to-fix/handoff.py /tmp/nova-trace-to-fix --verify
```

`--verify` writes nothing and names every value of the saved `handoff.json` that no longer matches the
files. The issue ID and the commits are recorded as you give them: nothing checks them. Nothing is
sent: opening the pull request is yours.

## Use it with your own agent

- Capture with `NOVA_CAPTURE_LEVEL=forensic`. Below it, `record.tool` results are not kept and the
  replay refuses the call. This level stores content: read
  [`nova capture`](../../docs/cli-reference.md#nova-capture) first.
- Print one JSON line with `code` and `output`, as `agent.py` does. The capsule of a replay does not
  record which version of the code ran, so the program has to say it. `nova capture` can record the
  [git commit](../../docs/cli-reference.md#recording-the-git-commit-experimental), but `nova replay`
  does not. Write `sha256:` before the digest: 64 bare
  hex digits are redacted as a possible key. Do not return it from a recorded tool, because a replay
  would answer with the old digest.
- Run `check.py` yourself, on any machine that has the capsules, the sources and NovaFabric:

```bash
uv run python examples/mlflow-trace-to-fix/check.py RECORDED BEFORE AFTER \
  --before-source agent.py --after-source agent_fixed.py --schema expectation.json
```

## What this does not show

- **That production is fixed.** One recorded input was replayed, with the tool results of that day.
- **A fix that asks for something new.** If the fixed code makes a call that was not recorded, or
  leaves one out, the mocked replay fails. By default, a `record.tool` function that was not recorded
  is not run.
  A plain function has no such protection: [it runs for real](../../docs/architecture/replay-modes.md#what-replay-does-not-do-today).
- **That the expectation is right.** A person wrote it. Have somebody else review it.
- **All the code that ran.** The digest covers one file, and the program states it itself. Imported
  modules and packages are not covered.
- **Who made the capsules.** The seal key is made on this machine.
- **That the trace and the capsule are one execution.** The link is what you stated, and MLflow tags
  can be changed by anyone with write access.

Nothing here opens a pull request, closes an MLflow issue or deploys. To hand the result on with an
incident, see
[`nova incident handover`](../../docs/cli-reference.md#nova-incident-handover-experimental).
