# Ray Core tasks and actors (experimental)

An opt-in decorator that writes one Run Capsule for each observed execution of a Ray task or
actor method. Ray is not a NovaFabric dependency; install it yourself (`pip install "ray>=2.61"`).

**Tested with Ray 2.61.0** on Python 3.12, one local node: tasks, nested tasks, retries, a worker
crash, actor restarts, reused workers, plain, `async def` and inherited actor methods, a model call
inside a task, and a capsule that is sealed in the worker and verified later without the key or a
network. No other Ray version was tested. In NovaFabric 0.122.0 and earlier, passing `nova_context`
to an **actor method** fails with a `TypeError`; tasks are not affected.

```python
import ray
from novafabric.adapters.ray_core import capture_task, child_invocation, new_invocation


@ray.remote
@capture_task("score")
def score(item: str) -> str:
    return item.upper()


@ray.remote
@capture_task("fan-out")
def fan_out(items: list[str]) -> list[str]:
    # child_invocation() names this execution as the parent of each nested call.
    return ray.get([score.remote(i, nova_context=child_invocation()) for i in items])


ray.get(fan_out.remote(["a", "b"], nova_context=new_invocation()))
```

Put `capture_task` **under** `ray.remote`. For an actor, decorate the methods, not the class, and
pass the context in the same way:

```python
@ray.remote
class Counter:
    def __init__(self) -> None:
        self.n = 0

    @capture_task("increment")
    def increment(self) -> int:
        self.n += 1
        return self.n


counter = Counter.remote()
ray.get(counter.increment.remote(nova_context=new_invocation()))
```

`ray.method(...)` options work above or below `capture_task`. Inherited methods work. A misspelled
argument name is still refused by Ray with its usual `TypeError`.
`async def` methods work. Generator tasks are refused. `nova_context` is optional.

## Where capsules go

On the node that ran the task, in `data_dir` if you pass one, else the usual adapter store of that
worker process. Nothing is sent anywhere. On a multi-node cluster, collect the directories
yourself or point `data_dir` at shared storage. [Ray Core on KubeRay](kuberay-rayjob.md) shows this
with a RayJob and a volume.

## What a capsule says

`extensions["io.novafabric.ray"]` in `capsule.yaml`:

| Field | Meaning |
|---|---|
| `logical_id` | The operation. The same across Ray retries **only** when the caller passed `nova_context`. |
| `logical_id_source` | `caller`, `nested_local_call` or `generated_in_worker`. |
| `parent_run_id`, `parent_resolution` | The declared parent. `found_locally` means its directory is in this node's store; `unresolved` means it could not be seen here, not that it does not exist. |
| `ray` | `job_id`, `node_id`, `worker_id`, `task_id`, `actor_id` as Ray reports them; a missing one was not readable. |

The capsule's own `run_id` identifies this one execution attempt.

## Observed and not observed

| Observed | Not observed |
|---|---|
| The function started, and how it ended: success, exception, cancelled (`partial`) | Ray's attempt number |
| Model calls made inside it over the hooked clients | Calls that were queued, rejected or never reached the function |
| | The outcome when the worker process dies: a directory without `capsule.yaml` is left |
| | Arguments and return values (not recorded by this adapter) |

## What it costs

The capsule is written before the call returns, so its cost is added to every call. Measured once,
on 2026-12-24 (Ray 2.61.0, Python 3.12.16, one Linux VM with 32 virtual CPUs and an ext4 disk), 100
tasks that do nothing, one at a time: 92 ms at the median with capture, 4.5 ms without. All 100
capsules were there, about 15 KB each and 45 KB of disk space. That build wrote each capsule more
slowly than this one. Capture tasks that run for seconds, not tasks that run for milliseconds.

## Actor restarts and reused workers

When an actor process dies and Ray starts it again (`max_restarts`), or a worker runs one call
after another:

- The call that was running when the process died leaves a directory without `capsule.yaml`.
  NovaFabric reports it as an incomplete capsule, never as finished; `aggregate_ray_attempts`
  rejects it as `incomplete_capture`.
- The restarted actor is a new process, so it holds no context from the old one. If Ray runs the
  call again (`max_task_retries`), the new capsule has the same `logical_id` only when you passed
  `nova_context`.
- `actor_id` stays the same across a restart and `worker_id` changes. No field says that a restart
  happened.
- A call gets its context only from its own `nova_context`, not from an earlier or overlapping
  call in the same worker.

## Grouping attempts (experimental)

`aggregate_ray_attempts` reads capsule directories you collected and groups them by `logical_id`.
It writes nothing and does not need Ray. It first ships in 0.124.0.

```python
from pathlib import Path

from novafabric.evidence.ray_attempts import aggregate_ray_attempts

context = new_invocation()  # keep the ids you send: they are the expected set
ray.get(score.remote("a", nova_context=context))

# Pass directories only. Keep the hidden lock file beside the directory of an unfinished attempt.
capsules = [d for d in Path("capsules").iterdir() if d.is_dir()]
report = aggregate_ray_attempts(capsules, expected_logical_ids=[context.logical_id])
print(report.completeness)
```

- The same capsule `run_id` and digest twice counts once. One `run_id` with two digests is a
  conflict and none of its copies is used.
- `partial`: something is known to be absent or unusable. The report names it: `rejected` (by
  directory name, which is the run id), `conflicts`, `missing_logical_ids`, or
  `missing_parent_run_ids`. `unknown`: nothing is known to be absent, but you gave no expected
  set. `complete`: nothing is known to be absent and every expected operation has a usable capsule.
- `complete` is about which capsules are there, not about how the attempts ended. Read these too:
  `not_successful` (run ids of attempts that failed, were cancelled or stopped),
  `repeated_logical_ids` (more than one attempt, for example a retry or a second execution) and
  `logical_ids_without_success`. Each is `None` in a report of an earlier version.
- The attempts listed are a **lower bound** (`attempts_observed: lower_bound`). An attempt that
  left no capsule cannot be seen, so one listed success does not show that the call ran once.
- `completeness` stays one of those three words. A `complete` report also has
  `completeness_assurance`: `verified` or `candidate-complete`. It is `None` for
  `partial` and `unknown`, and in a report of an earlier version.
- `verified` needs all of these, else the report reads `candidate-complete`:
  - you pass `expected_set_trusted=True`. This is your statement that the expected ids come from a
    source no worker can write, such as a list the driver kept. NovaFabric cannot check it;
  - every listed attempt succeeded and no operation has more than one (`not_successful` and
    `repeated_logical_ids` are empty). A retried call therefore stays a candidate;
  - no capsule names an operation outside the expected set (`unexpected_logical_ids` is empty).
    An id made inside a worker, as `child_invocation()` does, is not in a list the driver kept, so
    a report over such nested calls stays a candidate;
  - you pin a trust anchor: `signer_ca_bundle` (PEM CA certificates) or `signer_public_key` (one
    PEM public key). Keep that file yourself; do not take it from the capsules;
  - every capsule used, a parent of another kind included, has a seal that covers its files and
    checks against each anchor you gave. An unsealed capsule, a seal over the manifest only, or a
    seal made with another key is not enough.
- Without a pin nothing is `verified`: whoever can write to the store can seal a changed capsule
  again with a key of their own, and it still reads `valid`. A pin that fails lowers only
  `completeness_assurance`; the capsule is still used.
- `verified` means no more than `complete` about attempts that were never observed, and it does
  not make true what a worker claimed before it was sealed.
- `missing_parent_run_ids` lists each parent that a capsule names and that has no usable capsule in
  the set. A parent can be another kind of capsule, such as the driver's: pass its directory too.
- An attempt that did not finish is listed in `rejected` next to the attempt that succeeded, with
  the `logical_id` and `parent_run_id` it recorded when it started. They are in the hidden
  `.<run_id>.capture.lock` file beside its directory: **collect that file too**. Without it, or
  for an attempt of an older version, `logical_id` is `None`: not known. If the attempt was never
  collected and no child names it, nothing shows that it existed.
- A retried task that makes nested calls with `child_invocation()` makes new ones on each attempt,
  so each attempt's children are separate operations.
- A copy that does not hold what its own manifest lists, such as one whose transfer stopped half
  way, is rejected as `damaged_copy`. Collect it again in the same place. If you keep it beside the
  whole copy, the two are a conflict, and `rejected` names the damaged directory.
- A capsule whose capture records `metadata.finalization_error` is rejected as
  `incomplete_capture`, so it cannot make a report `complete`. This first ships in 0.124.0.
- `complete` does **not** mean that every attempt was observed or that any attempt succeeded.
- The digest tells two different copies of one capsule apart. It does not by itself show that a
  single copy is unaltered. For that, look at `seal` on each attempt: `valid`, with the `signer`
  its certificate names, or `absent`, which means not sealed. A capsule with a broken or removed
  seal is rejected as `invalid_seal`, and its `seal` says why. This includes a capsule you unsealed
  on purpose, for example with `nova redact`.
- There is no CLI command and no store search: you pass the directories.

## When the capsule store is not reachable

- A call that starts while `data_dir` cannot be written runs without a capsule. The worker's log has
  a warning; no counter keeps the loss. The capsule is not written later: the work goes on, the
  record of that call is lost.
- The report names the call in `missing_logical_ids` only when you pass the ids you sent as
  `expected_logical_ids` **and no other attempt of the same call was captured**. Without the ids the
  answer is at best `unknown`.
- If Ray ran the call again and that attempt was captured, nothing shows the lost one: the report can
  read `complete` with one successful attempt. This is why the attempts are a lower bound.
- A late capsule needs no repair step: run `aggregate_ray_attempts` again over what you have now.

## What can be claimed falsely

`logical_id`, `parent_run_id` and the `ray` identifiers are what the worker process wrote. They are
not proof that a call ran.

- The worker checks the form of the `nova_context` it receives. One that is malformed is ignored with
  a warning, and the call gets a generated `logical_id`.
- The report refuses identifiers of another form and a capsule that names itself as its parent
  (`not_a_ray_attempt`). It does not check that parents form a tree without loops.
- **Without a seal, whoever can write to the store can claim any operation**, and the report believes
  it. With a [seal](../novaseal-configuration.md), a later change is rejected as `invalid_seal`. A seal does not
  make true what the worker claimed before it.
- **A deleted seal is noticed only where something still shows it**: the seal log of the host that
  makes the report, a kept `.seal.unsealed-…` directory or an `unseal-record.json`. Otherwise the
  capsule reads `absent`, so if you seal your capsules, treat `absent` as a loss. A seal log in
  Postgres is not read.
- A capsule that was changed and sealed again with another key reads `valid`, unless you pin your
  signing CA with [`ca_bundle`](../novaseal-configuration.md#ca_bundle--signer-certificate-chain-validation-adr-0055).

## Limits

- The top-level `parent_run_id` manifest field is not set yet, so tools that build a run tree from
  it do not see these links; read the extension.
- Each execution writes and scans a capsule on local disk. Do not put it on very short, high-rate
  tasks without measuring the cost on your hardware; no figure is published.
- In an async actor, concurrent methods share one set of process-wide hooks. Check
  `metadata.wire_capture`: anything other than `installed` means the model-call stream of that
  capsule may be incomplete or mixed.
- An exception message is stored only at the `forensic` and `air_gapped` capture levels, after the
  secret scan. Below them the capsule records the error type.
- If capture cannot start, the task runs without a capsule. Strict concurrent-capture refusal and
  replay divergence are deliberate refusals and are still raised.
- The adapter does not record arguments or return values, but the model-call hooks record request
  messages and response text by default, and these can quote them.
- The secret scan finds known key formats and known secret values. It is not proof that an
  exception message or `runtime_env` value of another shape is absent.
- These capsules cannot re-run the task: replay has no command to start.
