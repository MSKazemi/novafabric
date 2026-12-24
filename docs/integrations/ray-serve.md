# Ray Serve request receipts (experimental)

An opt-in decorator that writes at most one Run Capsule, holding metadata only, for each request a
deployment method handles. **It is not a complete request log:** under steady load many receipts are
[dropped](#cost-and-limits). Ray is not a NovaFabric dependency; install it yourself
(`pip install "ray[serve]"`). This adapter first ships in NovaFabric 0.124.0.

The tests use stand-ins for the Ray Serve API. The
[demo](https://github.com/MSKazemi/novafabric/tree/main/examples/ray-serve-capture) also ran against a
real Ray Serve 2.61.0 on 2026-12-24, two replicas on one Linux machine. The way the adapter follows a
streamed answer was changed after that run, and only the stand-in tests cover the change. No
multi-node cluster was tried.

```python
from ray import serve
from novafabric.adapters.ray_serve import capture_request


@serve.deployment
class Chat:
    @capture_request("chat")
    async def __call__(self, request):
        ...
```

Put `capture_request` on the method, not on the class. Sync, `async def` and generator methods
work. To record what a *client* saw, including request and response
text, see [`examples/ray-serve-capture`](../../examples/ray-serve-capture/README.md).

## Recording the request id

Ray Serve has no public function that returns the current request id (checked against Ray 2.61.0),
and NovaFabric does not read headers by itself. To record the id, say where it is. For HTTP, Ray
Serve documents the [`X-Request-ID` header](https://docs.ray.io/en/latest/serve/monitoring.html#set-request-id):

```python
    @capture_request("chat", request_id=lambda self, request: request.headers.get("x-request-id"))
    async def __call__(self, request):
        ...
```

The function gets the same arguments as the method and runs in the request path, so keep it to a
lookup. Only its return value is recorded, and only if it is 1 to 128 letters, digits or `. _ : -`;
anything else, or an exception in the function, gives `unknown` and the request continues. The
client can choose the header, so ids can repeat or be forged: use the id to find matching Ray Serve
log lines, not to prove who called. `run_id` is the unique one.

## What a receipt says

`extensions["io.novafabric.ray_serve"]` in `capsule.yaml`. A value that could not be read is
`unknown`; values are cut at 256 characters.

| Field | Meaning |
|---|---|
| `app_name`, `deployment`, `replica_id` | From `serve.get_replica_context()` (a Ray *developer* API). |
| `multiplexed_model_id` | From `serve.get_multiplexed_model_id()` (beta). The caller chooses it, so it is a claim, not proof of which model answered. |
| `request_id` | What your `request_id=` function returned, otherwise `unknown`. The client can choose it. |
| `outcome_scope` | What the status speaks about. `handler_return`: how the method ended. `stream_end`: how the stream of a generator method, or of a returned response with an async `body_iterator` such as Starlette's `StreamingResponse`, ended. |

The capsule also has the usual `run_id` (one per request), start and end times, `status`, the
exception **type** on failure, and the environment record every capsule has. Arguments, return
values, headers and exception messages are not recorded, apart from the one id you select above.

The `status` is `success`, `failure` when the method or its stream raised, or `partial` when it was
stopped: `metadata.partial_reason` is `cancelled` for a cancelled request and `abandoned` for a
stream that nobody read to its end. It is `unknown`, also with `partial`, when the answer was a stream
whose end could not be seen: a response object that does not accept a wrapped body, or **one streaming
response object returned for several requests at the same time**, because nothing tells which read belongs
to which request (from then on this holds for every receipt of that object). The answers are not affected.
Two things the status does not say:

- An HTTP error that the method *returns*, such as a `JSONResponse` with status 500, is a `success`.
- A client that hangs up after the last event it wants (`data: [DONE]`) but before the end of the
  stream has cancelled the request.

## Retries, rerouting and replica restarts

Each time a replica runs the method there is at most one receipt, with its own `run_id` and the
`replica_id` that ran it.

- **A client that retries** with the same `X-Request-ID` gets at most one receipt per handled attempt.
  Receipts with the same id are never merged.
- **A request Ray Serve sends to another replica** because the first one was full or gone has a
  receipt only from the replica that ran it. The attempts before it are not recorded.
- **A replica that crashes** leaves no receipt for the requests it was handling, and loses the
  queued ones. A missing receipt therefore does not show that a request did not run.
- **A replica that is stopped normally** finishes its requests first, but Ray Serve then kills the
  process, so queued receipts are lost unless the deployment waits for them:

```python
from novafabric.adapters.ray_serve import capture_request, flush


@serve.deployment
class Chat:
    @capture_request("chat")
    async def __call__(self, request):
        ...

    def __del__(self):  # Ray Serve calls it before it stops the replica
        flush()
```

What Ray Serve does here was read in the source of Ray 2.61.0.

To find the receipt of a call that a client captured with `nova capture`, compare the
`x-request-id` response header in the client's `model-calls.jsonl` with `request_id`. That is a
correlation, not proof: the client can choose the id.
[`demo.py`](../../examples/ray-serve-capture/demo.py) does it.

## Cost and limits

- The request path reads the context and queues a record; a background thread writes, scans and
  finalizes the capsule, in the same process, so it competes with the method for the CPU. No
  overhead figure is published; `demo.py` measures it on your machine.
- At most 64 receipts wait per replica. When the queue is full, further receipts are **dropped**.
  Nothing counts them: a replica logs a warning for the first one and only debug messages after it.
  Nothing in the store says how many are missing. **Expect this under steady load:** in one run of
  `demo.py` on Ray 2.61.0 (two replicas, 32 CPUs, small requests sent one after another, about 10 ms
  each), only 1460 of 3120 requests kept their receipt.
- A replica that is killed can also leave a directory without `capsule.yaml`.
- Model calls made inside the request are not recorded (`metadata.wire_capture` is
  `skipped-concurrent`), and a receipt holds no link to a client's capsule.
- Capsules are written on the replica's node, in `data_dir` if you pass one, else the usual
  adapter store. Nothing is sent anywhere, and these capsules cannot be re-run by replay.
