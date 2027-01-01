# Ray Serve request receipts (experimental)

An opt-in decorator that writes at most one Run Capsule, holding metadata only, for each request a
deployment method handles. **It is not a complete request log:** under steady load many receipts are
[dropped](#cost-and-limits). Ray is not a NovaFabric dependency; install it yourself
(`pip install "ray[serve]"`). This adapter first ships in NovaFabric 0.124.0.

The tests use stand-ins for the Ray Serve API. The
[demo](https://github.com/MSKazemi/novafabric/tree/main/examples/ray-serve-capture) also ran against a
real Ray Serve 2.61.0 on 2026-12-24, two replicas on one Linux machine: full, closed and cancelled
streams, a replica that dies, a client's retry and a normal stop. No multi-node cluster was tried.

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
work. To record what a *client* saw, see
[`examples/ray-serve-capture`](../../examples/ray-serve-capture/README.md). `nova capture` stores
request and response text by default; that example passes a masker, so its capsule does not.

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

## Declaring the model revision and image

A deployment can say what it is configured to run. Both arguments are optional, and neither is in
0.128.0 or earlier.

```python
    @capture_request(
        "chat",
        model_revision="org/model@9f3c1e2",
        image_digest="sha256:<the 64 hex digits of the deployed image>",
    )
    async def __call__(self, request):
        ...
```

They are recorded **as declared**, as `configured_model_revision` and `declared_image_digest`.
A value of another shape is recorded as `unknown`, with a warning in the replica's log.
NovaFabric checks neither of the two, against model files or against the registry, so neither
shows which weights answered. For a digest of model files on the replica's disk, use
[`model_files=`](#a-digest-of-the-model-files).

## Saying which deployment is the ingress

An application with an ingress deployment in front of the model deployment has two receipts for
one request. Let each say which part it is, and give both the same `request_id=`; a join can then
link the client's call to the two. Not in 0.129.0 or earlier.

```python
    @capture_request("router", role="ingress", request_id=...)   # takes the client's request
    ...
    @capture_request("chat", role="model", request_id=...)       # answers it behind the ingress
```

The only values are `ingress` and `model`; another one is recorded as `unknown`, with a warning.
It is recorded as declared, in `declared_role`, and nothing checks it.

## A digest of the model files

```python
@capture_request("chat", model_files="/models/llama-3-8b", model_files_max_bytes=20 << 30)
async def __call__(self, request): ...
```

`model_files` is a file or a directory **as the replica sees it**; use an absolute path. Each
replica process reads it, once when the read succeeds, in the thread that writes receipts and never on the request path,
and every receipt it writes afterwards has `model_files_digest` with
`model_files_digest_source: verified`. The digest is computed as
[for a Ray Train checkpoint](ray-train.md#what-a-capsule-says). The path and file names are not
recorded.

- It says what was on disk when it was read. It does not show that these files were loaded, or
  that they answered the request. A change made later is not seen until the replica restarts.
- By default at most 1 GiB and 1000 directory entries are read; a larger tree, a link, a special
  file or an unreadable path gives `unknown` and `model_files_not_verified_reason`.
- A path that could not be read (`unreadable`) or changed while it was read
  (`changed_while_reading`) is read again for a later receipt, at least 10 seconds after the last
  read, three reads in all; the receipts in between say what that read said. The other reasons
  are kept for the life of the process.
- Reading takes CPU time in the replica. Receipts wait meanwhile, and a full queue drops them
  (`receipts_lost`).

## What a receipt says

`extensions["io.novafabric.ray_serve"]` in `capsule.yaml`. A value that could not be read is
`unknown`; values are cut at 256 characters.

| Field | Meaning |
|---|---|
| `app_name`, `deployment`, `replica_id` | From `serve.get_replica_context()` (a Ray *developer* API). |
| `multiplexed_model_id` | From `serve.get_multiplexed_model_id()` (beta). The caller chooses it, so it is a claim, not proof of which model answered. |
| `request_id` | What your `request_id=` function returned, otherwise `unknown`. The client can choose it. |
| `configured_model_revision`, `declared_image_digest` | [What the deployment declared](#declaring-the-model-revision-and-image), otherwise `unknown`. Not checked. Not in 0.128.0 or earlier. |
| `declared_role` | [`ingress` or `model`](#saying-which-deployment-is-the-ingress) as the deployment declared it, otherwise `unknown`. Not checked. Not in 0.129.0 or earlier. |
| `model_files_digest`, `model_files_digest_source`, `model_files_not_verified_reason` | Only with [`model_files=`](#a-digest-of-the-model-files): the digest of what the replica process read there (`verified`), or `unknown` and why. Not in 0.128.0 or earlier. |
| `receipts_lost` | How many requests of this replica process had lost their receipt when this one was written: a full queue, or a receipt that could not be written. A number, from 0. Not in 0.124.0. |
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

## Joining a client's calls to receipts

`join_serve_evidence` matches the model calls in the capsules `nova capture` wrote on the client
with receipts, by `X-Request-ID`. It is a Python function; there is no CLI command. It reads the
capsules, writes nothing and does not need Ray. It is not in 0.128.0 or earlier.

```python
from pathlib import Path

from novafabric.evidence.ray_serve_join import join_serve_evidence

report = join_serve_evidence(
    client_capsules=[Path("client-runs/01J...")],
    replica_capsules=[p for p in Path("receipts").iterdir() if p.is_dir()],
)
for join in report.joins:
    print(join.request_id, join.outcome, [r.status for r in join.receipts])
```

**A join is a correlation, not proof.** The client can choose the id, so it shows neither that the
replica handled that call nor which model answered.

| In the report | Meaning |
|---|---|
| `joins`, `outcome: correlated` | One client call carries the id, and either one receipt, or one `ingress` and one `model` receipt of the same application ([declared roles](#saying-which-deployment-is-the-ingress)). Each keeps its own status: a call can be `error` while a replica recorded `success`. |
| `joins`, `outcome: ambiguous` | Any other case where the id is on several calls or receipts: a retry, two clients, a copied or forged id, or a repeated `run_id` under two ids. Nothing is picked. |
| `client_calls_without_receipt` | No receipt has the id, or the client's capsule holds no id. A dropped receipt looks the same, so this does not show that the request did not run. |
| `receipts_without_client_call` | No given client capsule has the id. |
| `conflicts`, `rejected`, `duplicate_deliveries` | Capsules that were not used, with the reason, and copies counted once. |

- **The two sets stay apart.** A receipt is never read as the client's evidence: one given as a
  client capsule is rejected as `not_a_client_capsule`. Nothing is added up across the two sides.
- **One model call is counted once.** When the capsule holds both the SDK's record of a call and
  the records of its HTTP requests, the report lists the call, not its requests.
- **Which calls have an id.** Calls through the `openai` SDK record the reply's `x-request-id` as
  `provider_request_id`. A plain HTTP call, or an older capsule, has it only in the recorded
  response headers, and `nova capture` records HTTP calls only to URLs in its URL registry
  ([the example](../../examples/ray-serve-capture/README.md) sets one with
  `NOVAFABRIC_URL_REGISTRY`). A call that is not in the capsule is not in the report.
- **Several decorated deployments** that are given the same id each have a receipt. Without
  declared roles the id reads as `ambiguous`; so do two `model` deployments that answer one
  request, and deployments of two applications. `deployment` in each receipt says which is
  which. Ray Serve's HTTP proxy itself writes no receipt.
- **A linked pair is still a correlation.** A receipt can be dropped, so an ingress receipt of one
  attempt and a model receipt of a retry that reused the id can be linked as one.
- **Model identity.** A call's `requested_model` and `answered_model`, and a receipt's
  `multiplexed_model_id`, `configured_model_revision` and `declared_image_digest`, are what each
  side claimed. A receipt's [`model_files_digest`](#a-digest-of-the-model-files) is of files the
  replica process read. None shows which weights answered, so the report says
  `weights: not_verified`.
- **Source trust.** `source_trust` names, for each recorded field, where its recorder got the
  value: `observed`, `ray_reported`, `client_asserted`, `server_asserted` or
  `user_code_asserted`. It says nothing about how true a value is, and a seal does not change it.
- **The join knows no tenant.** Give it the capsules of one client and only the receipts that
  client may see.
- **Seals.** A capsule with a broken or removed seal is not used. `seal` and `signer` in each
  entry say how a used capsule is sealed; an unsealed one is used too.

## Cost and limits

- The request path reads the context and queues a record; one background thread per replica writes,
  scans and finalizes the capsule, in the same process, so it competes with the method for the CPU.
- At most 64 receipts wait per replica. When the queue is full, further receipts are **dropped**.
  **Expect this under steady load.** The set of receipts is complete only while requests arrive more
  slowly than one thread writes them.
- To see how many are missing, take the highest `receipts_lost` for each `replica_id` and add them
  up. Receipts are dropped only while others wait to be written, so a later receipt carries the
  count, unless the replica is killed first: then neither the last losses nor the queued receipts
  are recorded. The replica's log has a warning for the first loss of each kind only.
- A receipt is about 15 KB in several small files, 45 KB of disk space on ext4 with 4 KB blocks.
- A replica that is killed can also leave a directory without `capsule.yaml`.
- Model calls made inside the request are not recorded (`metadata.wire_capture` is
  `skipped-concurrent`), and a receipt holds no link to a client's capsule
  ([join them by request id](#joining-a-clients-calls-to-receipts)).
- Capsules are written on the replica's node, in `data_dir` if you pass one, else the usual
  adapter store. Nothing is sent anywhere, and these capsules cannot be re-run by replay.

### Measured once

On 2026-12-24, with an earlier build that wrote each receipt more slowly: Ray Serve 2.61.0, Python
3.12.16, two replicas on one Linux VM with 32 virtual CPUs, 63 GB of memory and an ext4 disk. Small
requests to a synthetic endpoint over loopback, 3 repeats of 15 seconds per row and mode.

| Load | Requests/s without and with receipts | p50 without, with | p95 without, with | Receipts kept | From the end of a request to its receipt (p50) |
|---|---|---|---|---|---|
| 10 requests/s | 10.0, 10.0 | 13.3, 13.5 ms | 15.1, 17.2 ms | 450 of 450 | 0.09 s |
| one at a time | 97.7, 83.1 | 10.2, 11.3 ms | 11.9, 16.7 ms | 1302 of 3752 | 6.3 s |
| 8 connections | 312.9, 312.4 | 25.0, 25.2 ms | 35.1, 35.7 ms | 1227 of 14087 | 6.6 s |

So **10 requests per second over two replicas is the highest rate at which every receipt was kept**;
no rate between 10 and 83 was tried. A replica wrote about 10 receipts per second. This is one
machine and one kind of request, not a promise: `demo.py` measures yours.

### Why there is one writer

More than half of the time to write a receipt was Python work when we measured it without Ray: the
environment record, the secret scans and the manifest. A second thread would wait for the same
interpreter lock, and so would your requests; four threads wrote about a quarter more than one. The
rest is waiting for the disk, because each file of a receipt is synced before it is renamed into
place. Neither the scans nor the syncs were removed to go faster.
