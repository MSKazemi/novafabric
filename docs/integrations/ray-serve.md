# Ray Serve request receipts (experimental)

An opt-in decorator that writes one Run Capsule for each request a deployment method handles,
holding metadata only. Ray is not a NovaFabric dependency; install it yourself
(`pip install "ray[serve]"`). It is tested with stand-ins for the Ray Serve API, **not yet against
a running Ray Serve**.

```python
from ray import serve
from novafabric.adapters.ray_serve import capture_request


@serve.deployment
class Chat:
    @capture_request("chat")
    async def __call__(self, request):
        ...
```

Put `capture_request` on the method, not on the class. Sync and `async def` methods work.
Generator handlers are refused. To record what a *client* saw, including request and response
text, see [`examples/ray-serve-capture`](../../examples/ray-serve-capture/README.md).

## What a receipt says

`extensions["io.novafabric.ray_serve"]` in `capsule.yaml`. A value that could not be read is
`unknown`; values are cut at 256 characters.

| Field | Meaning |
|---|---|
| `app_name`, `deployment`, `replica_id` | From `serve.get_replica_context()` (a Ray *developer* API). |
| `multiplexed_model_id` | From `serve.get_multiplexed_model_id()` (beta). The caller chooses it, so it is a claim, not proof of which model answered. |
| `request_id` | Always `unknown`: Ray Serve has no public getter for it. |
| `outcome_scope` | `handler_return`: the status is how the method ended. A streaming response it returned may still fail later. |

The capsule also has the usual `run_id` (one per request), start and end times, `status`, the
exception **type** on failure, and the environment record every capsule has. Arguments, return
values, headers and exception messages are not recorded.

## Cost and limits

- The request path reads the context and queues a record; a background thread writes, scans and
  finalizes the capsule. No overhead figure is published.
- At most 64 receipts wait per replica. When the queue is full, further receipts are **dropped**,
  logged and counted, so the set of capsules is not a complete request log.
- A replica that is killed loses its queued receipts and can leave a directory without
  `capsule.yaml`. `novafabric.adapters.ray_serve.flush()` waits for the queue, for example from a
  deployment's shutdown hook.
- Model calls made inside the request are not recorded (`metadata.wire_capture` is
  `skipped-concurrent`), and receipts are not linked to client capsules.
- Capsules are written on the replica's node, in `data_dir` if you pass one, else the usual
  adapter store. Nothing is sent anywhere, and these capsules cannot be re-run by replay.
