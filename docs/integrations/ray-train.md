# Ray Train workers (experimental)

An opt-in decorator that writes one Run Capsule for each execution of a training loop on one Ray
Train worker. Ray is not a NovaFabric dependency; install it yourself. This adapter first ships in
NovaFabric 0.124.0. Most tests use a stand-in for
`ray.train`. Four ran on 2026-12-24 on a real Ray 2.61.0, with two workers on one Linux machine: a
complete run, a worker that raises, a worker that is killed, and a restart from a checkpoint. No
multi-node cluster was tried. A fifth, on 2026-12-30, linked a restart to the attempt it resumed,
and a sixth that day kept two Ray Tune trials, each a two-worker run, apart.

Dataset and model references, restored checkpoints and the report fields about them are not in a
release yet (they follow 0.128.0).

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
| `restored_checkpoints`, `datasets`, `models` | The same for `record_restored_checkpoint`, `record_dataset` and `record_model`; present only when called. |

The report's `dropped_entries` names each capsule that dropped entries, the kind and the number.
References, links and conflicts can be missing for such a worker.

Every entry carries `digest` with `digest_source`:

- `verified`: this process read the bytes and computed the digest. It says what was on disk at
  that moment, not that training produced it or that the copy at `ref` is the same.
- `self_reported`: the `digest=` you passed, not checked.
- No `digest`: neither was available; `not_verified_reason` says why.

`ref` is always your own statement. Userinfo, query and fragment are removed from a URL; a URL that
cannot be parsed is left out (`ref_rejected`) and the digest is kept. Both behaviours first ship in
0.124.0. A `revision` is cleaned in the same way (`revision_rejected`), and so are a name such as
`user:password@host/path` and a `?name=value` part of a name that is not a URL. A value in which a
password could still be left (an unusual user name, a URL inside a URL) is left out like one that
cannot be parsed. A credential that is part of a path is kept: do not put one there.

A file's digest is its SHA-256. A directory's is the SHA-256 of the line `novafabric-tree-v1`
followed by one `[relative path, size, sha256]` JSON line per file, sorted by path; empty
directories do not count.

## Link datasets and models

```python
from novafabric.adapters.ray_train import record_dataset, record_model

# inside the captured loop
record_dataset(shard_dir, ref="s3://bucket/sales", revision="2026-12-01")
record_model(ref="models:/base/3", digest="sha256:<hex from your registry>")
```

Only the reference, your `revision` and a digest are kept, never the data or the weights. The
digest is computed as for a checkpoint, so the same files give the same value later, and you can
check the link by recording them again. A path larger than the limits below is recorded without a
verified digest (`not_verified_reason`). A name is your statement: use the same `ref` on every
worker that reads the same files, and another one for each shard.

## Link a restart to the attempt it resumed

```python
saved = ray.train.get_checkpoint()
if saved is not None:
    with saved.as_directory() as folder:
        record_restored_checkpoint(folder)
```

Record what you save with `record_checkpoint` **before** `ray.train.report`. A restarted worker
that records the restored directory has the same digest, and the report links the two capsules.

A worker that records a restore of what it had itself saved earlier has only reloaded it
(`saved_here` in the entry). A restore recorded before the save came from another execution: if no
given capsule saved that digest first, the worker is in `unlinked_restores`, even when this or
another worker saves the same files again. So record the restore before you save.

## Which identity is which

| Identity | What it names | Where it comes from |
|---|---|---|
| `run_id` | One capsule: one execution of the loop on one worker. A restart makes a new one. | NovaFabric |
| `world_rank`, `world_size` | The worker's place in its group. It is not an identity: a restarted worker has the same rank. | `ray.train.get_context()` |
| `experiment_name` | The Train run (`RunConfig(name=...)`). | `ray.train.get_context()` |
| `tune_trial.trial_id` | The Ray Tune trial that started the run. | You, `self_reported` |

The run itself has no identifier of its own in a capsule. It is the set of capsules you give to
the report.

## Ray Tune trials

A training worker cannot ask which Tune trial it belongs to: in Ray 2.61 it gets `None`. Read the
ID in the trial and pass it to the loop:

```python
import ray.train
import ray.tune
from ray.train.torch import TorchTrainer

from novafabric.adapters.ray_train import capture_train_worker, record_tune_trial


@capture_train_worker("train")
def train_loop(config):
    record_tune_trial(config["trial_id"])


def trial(config):
    trial_id = ray.tune.get_context().get_trial_id()
    TorchTrainer(
        train_loop,
        train_loop_config={**config, "trial_id": trial_id},
        scaling_config=ray.train.ScalingConfig(num_workers=2),
        run_config=ray.train.RunConfig(name=f"train-{trial_id}"),
    ).fit()
    ray.tune.report({"done": 1})
```

Pass `trial` to `ray.tune.Tuner`. Give `aggregate_train_workers` the capsules of one trial: two
trials in one set read `partial`, and `tune_trial_ids` names them. A sweep is not reported on as a
whole. Recording the trial ID is not in a release yet (it follows 0.128.0).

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
- `restored_from` lists `run_id`, `from_run_id`, `digest` and `digest_source` for each restored
  checkpoint that another capsule in the set recorded. A link says that both recorded the same
  bytes; with `self_reported`, at least one side did not compute the digest.
- `unlinked_restores` names the capsules that restored a checkpoint no capsule in the set
  recorded, or one with no digest. **The lineage is then partial**: a killed worker took its
  records with it, the capsule was not collected, or the checkpoint came from another run.
  It does not change `completeness`, which is about the ranks of this run.
- `references` lists each dataset and model with the capsules that recorded it.
  `reference_conflicts` names those recorded under one name with two digests or two revisions.
  It does not change `completeness` either.
- Rank, size and name are what the workers recorded, not proof that they ran.
- Each worker has a `seal` and a `signer`, with the meaning and the limits they have for
  [Ray Core](ray-core.md#what-can-be-claimed-falsely): a broken or removed seal is rejected as
  `invalid_seal`, `absent` means not sealed.

## Put MLflow beside the run

`reconcile_train_mlflow` reads the same capsule directories and the receipts you saved from the
[MLflow interop](mlflow.md): `link_run`, `publish_run` and `score_receipt`. It needs neither Ray
nor `mlflow`, asks no server and writes nothing.

```python
from pathlib import Path

from novafabric.evidence.ray_train_mlflow import reconcile_train_mlflow
from novafabric.interop.mlflow_link import read_receipt

capsules = [d for d in Path("capsules").iterdir() if d.is_dir()]
links = [read_receipt(p) for p in Path("receipts").glob("link-*.json")]
report = reconcile_train_mlflow(capsules, links=links)  # publishes=, scores= too
print(report.experiment_ids, report.without_mlflow, report.model_version_conflicts)
```

| Field | Meaning |
|---|---|
| `workers[].links` | The MLflow runs whose receipts name this capsule. `basis` is `tagged` (the receipt says the capsule's tags are on that run) or `declared` (nothing was written or read). `experiment_id` is known from a publish receipt only. |
| `workers[].score_names`, `trace_ids` | From the score receipts. Errored and overridden scores are left out. |
| `workers[].model_versions` | `name/version` from the capsule's [registered models](mlflow-registry.md) and from `record_model(ref="models:/<name>/<version>")`. |
| `model_version_conflicts` | Model names for which the capsules name more than one version. |
| `stale` | A receipt names the run, but with another digest: the capsule changed since, for example by `record_registered_model`. Record models first, then link or publish. |
| `without_mlflow` | No usable receipt and no model version was given. It does not say that MLflow was not used. |
| `unmatched_receipts` | Receipts that name none of the capsules given. |

A receipt is a file, not a signature, and it is not checked against a server here. Signed
[model version statements](mlflow-registry.md#signing-a-statement) are not read by this report. It
is not in a release yet (it follows 0.128.0).

## A signed bundle of the run

When [sealing is configured](../novaseal-configuration.md) (`nova seal init`), each worker capsule
is sealed. One signed Evidence Bundle can then hold all of them
([`nova evidence export-selection`](../cli-reference.md#nova-evidence-export-selection-experimental), experimental):

```bash
openssl genpkey -algorithm ed25519 -out bundle.pem
openssl pkey -in bundle.pem -pubout -out bundle.pub.pem
ls capsules > runs.txt   # every execution, the unfinished ones too
nova evidence export-selection $(dirname capsules/*/capsule.yaml) \
    --population runs.txt --key bundle.pem --require-seal --output run.zip
nova verify run.zip --public-key bundle.pub.pem
```

`--require-seal` refuses a capsule that has no seal. A killed worker left no capsule to include:
the bundle names it as left out and `nova verify` reports a PARTIAL hand-over. The bundle does not
show that `runs.txt` is every execution, and it does not contain the completeness report.

## Limits

- By default one call reads at most 1 GiB and 1000 directory entries (`max_bytes`,
  `max_entries`), 32 levels deep. Hashing happens in your training loop and takes time there.
- A link or special file anywhere in the checkpoint means no verified digest. Links in the
  directories *above* the path you pass are followed.
- Only calls from the thread running the loop are recorded.
- Each rank and each restart writes its own capsule on the node that ran it. Attempts are linked
  only by a restored checkpoint that you record; a capsule does not say which attempt it is.
- A Ray Tune trial is recorded only when you pass its ID in ([above](#ray-tune-trials)). The
  trial process itself writes no capsule. MLflow runs are not recorded by the workers; they are
  [put beside them afterwards](#put-mlflow-beside-the-run) from saved receipts.
- Checkpoint contents, datasets, model weights and the loop's arguments are not copied into the
  capsule. These capsules cannot re-run the training.
