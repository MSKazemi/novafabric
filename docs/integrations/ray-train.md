# Ray Train workers (experimental)

An opt-in decorator that writes one Run Capsule for each execution of a training loop on one Ray
Train worker. Ray is not a NovaFabric dependency; install it yourself. This adapter first ships in
NovaFabric 0.124.0. Most tests use a stand-in for
`ray.train`. Four ran on 2026-12-24 on a real Ray 2.61.0, with two workers on one Linux machine: a
complete run, a worker that raises, a worker that is killed, and a restart from a checkpoint. No
multi-node cluster was tried.

```python
from novafabric.adapters.ray_train import capture_train_worker, record_checkpoint


@capture_train_worker("train")
def train_loop(config):
    ...
    record_checkpoint(checkpoint_dir, ref="s3://bucket/run-1/checkpoint-3")
```

Pass `train_loop` to your trainer as usual. Its signature is unchanged. Coroutine and generator
functions are refused. If capture cannot start, the loop runs without it. With
`NOVAFABRIC_CAPTURE_STRICT=1`, a capture that would overlap another is refused with an error, as in
Ray Core. A replay divergence is raised too.

## What a capsule says

`extensions["io.novafabric.ray_train"]` in `capsule.yaml`:

| Field | Meaning |
|---|---|
| `worker` | `world_rank`, `world_size`, `local_rank`, `node_rank`, `experiment_name` as `ray.train.get_context()` reports them; a missing one was not readable. Environment variables are not used. |
| `checkpoints` | One entry per `record_checkpoint` call, at most 100 (`checkpoints_dropped` counts the rest). |

Checkpoint entries carry `digest` with `digest_source`:

- `verified`: this process read the bytes and computed the digest. It says what was on disk at
  that moment, not that training produced it or that the copy at `ref` is the same.
- `self_reported`: the `digest=` you passed, not checked.
- No `digest`: neither was available; `not_verified_reason` says why.

`ref` is always your own statement. Userinfo, query and fragment are removed from a URL; a URL that
cannot be parsed is left out (`ref_rejected`) and the digest is kept. Both behaviours first ship in
0.124.0.

A file's digest is its SHA-256. A directory's is the SHA-256 of the line `novafabric-tree-v1`
followed by one `[relative path, size, sha256]` JSON line per file, sorted by path; empty
directories do not count.

## What a failed worker leaves

| What happened | What is in the store |
|---|---|
| The loop raised an exception | A capsule with status `failure`. |
| The loop was stopped by `KeyboardInterrupt` or `SystemExit` | A capsule with status `partial`, with the checkpoints recorded until then. |
| The worker process was killed, by the system or by Ray after another worker failed | A directory without `capsule.yaml`. Readers reject it as `incomplete_capture`. |
| The capsule was copied only in part | Readers reject it as `damaged_copy`, and its rank is missing until the whole capsule is collected. |
| The worker never started, or capture could not start | Nothing. |
| Ray restarted the workers (`FailureConfig(max_failures=...)`) | One more capsule for each worker that ran again. |

`success` in one capsule is about that worker only. It says nothing about the others.

A checkpoint is read again each time you record it. If you record the one a restarted worker gets
from `ray.train.get_checkpoint()`, its digest is the same as before only if its files are the same.
If you also pass the earlier digest as `digest=` and the files differ, the entry has the new
`digest` and yours as `self_reported_digest`.

## Is the run complete? (experimental)

`aggregate_train_workers` reads the capsule directories of one run, from every node. It writes
nothing and does not need Ray.

```python
from pathlib import Path

from novafabric.evidence.ray_train_workers import aggregate_train_workers

# Directories only, the unfinished ones included: they show that a worker was killed.
capsules = [d for d in Path("capsules").iterdir() if d.is_dir()]
report = aggregate_train_workers(capsules, expected_workers=2)  # ScalingConfig(num_workers=2)
print(report.completeness, report.missing_ranks, report.not_successful)
```

- `complete`: each of the expected workers has exactly one capsule and its status is `success`.
- `partial`: something is known to be wrong, and the report names it. A worker did not succeed
  (`not_successful`), has no usable capsule (`missing_ranks`) or has more than one
  (`repeated_ranks`); a capsule was `rejected` or is in `conflicts`; or the capsules disagree about
  the size or the name of the run.
- `unknown`: nothing is known to be wrong, but you did not say how many workers there were.
- A run that Ray restarted reads `partial`, even if it ended well, **when a capsule or an unfinished
  directory of the failed workers is in the set**.
- When a failed execution left nothing (capture could not start, or its node or disk was lost before
  you collected), the restarted workers alone can read `complete`. Capsules do not say which attempt
  of the worker group they belong to, so capsules of two attempts can also fill each other's ranks.
- What the report lists is therefore a **lower bound** of what ran (`attempts_observed:
  lower_bound`). `complete` does not show that there was no failure or restart.
- With an elastic number of workers there is no single expected number, and a run whose size
  changed reads `partial`.
- A directory you did not collect cannot be noticed if its rank has another, successful capsule.
- Rank, size and name are what the workers recorded, not proof that they ran.
- Each worker has a `seal` and a `signer`, with the meaning and the limits they have for
  [Ray Core](ray-core.md#what-can-be-claimed-falsely): a broken or removed seal is rejected as
  `invalid_seal`, `absent` means not sealed.

## Limits

- By default one call reads at most 1 GiB and 1000 directory entries (`max_bytes`,
  `max_entries`), 32 levels deep. Hashing happens in your training loop and takes time there.
- A link or special file anywhere in the checkpoint means no verified digest. Links in the
  directories *above* the path you pass are followed.
- Only calls from the thread running the loop are recorded.
- Each rank and each restart writes its own capsule on the node that ran it. Attempts are not
  linked to each other.
- Ray Tune trials are not recorded. In Ray 2.61 a training worker cannot ask which trial it
  belongs to: `get_trial_id()` and the other trial calls of `ray.train.get_context()` raise an
  error. If you start one training run per trial, give each its own `RunConfig(name=...)`; it is
  recorded as `experiment_name`. MLflow runs are not recorded either.
- Checkpoint contents, datasets and the loop's arguments are not copied into the capsule. These
  capsules cannot re-run the training.
