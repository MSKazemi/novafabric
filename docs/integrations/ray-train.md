# Ray Train workers (experimental)

An opt-in decorator that writes one Run Capsule for each execution of a training loop on one Ray
Train worker. Ray is not a NovaFabric dependency; install it yourself. The adapter has been tested
against a stand-in for `ray.train` only, **not yet on a real Ray installation**.

```python
from novafabric.adapters.ray_train import capture_train_worker, record_checkpoint


@capture_train_worker("train")
def train_loop(config):
    ...
    record_checkpoint(checkpoint_dir, ref="s3://bucket/run-1/checkpoint-3")
```

Pass `train_loop` to your trainer as usual. Its signature is unchanged. Coroutine and generator
functions are refused. If capture cannot start, the loop runs without it.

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
0.125.0.

A file's digest is its SHA-256. A directory's is the SHA-256 of the line `novafabric-tree-v1`
followed by one `[relative path, size, sha256]` JSON line per file, sorted by path; empty
directories do not count.

## Limits

- By default one call reads at most 1 GiB and 1000 directory entries (`max_bytes`,
  `max_entries`), 32 levels deep. Hashing happens in your training loop and takes time there.
- A link or special file anywhere in the checkpoint means no verified digest. Links in the
  directories *above* the path you pass are followed.
- Only calls from the thread running the loop are recorded.
- Each rank and each restart writes its own capsule on the node that ran it. Attempts are not
  linked to each other. Ray Tune trials and MLflow runs are not recorded.
- Checkpoint contents, datasets and the loop's arguments are not copied into the capsule. These
  capsules cannot re-run the training.
