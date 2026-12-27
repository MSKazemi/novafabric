# Collector reference: the Go binaries

This page covers the Go side of the collector tier in `collector/`: the
`novafabric-spool-forwarder`, `novafabric-collector` and `novafabric-verifier` binaries,
the `libnovaspool` shared library, and the OpenTelemetry Collector Builder (OCB)
configuration. For each one it gives the usage, every flag with its default, the
environment variables, exit codes, the files it reads or writes, and a maturity label.
Everything here was checked against the source in `collector/cmd/*/main.go`,
`collector/internal/` and `collector/pkg/`.

The Python side of the same tier (`nova capture --emit-spool`, `nova collector rebuild`)
is in the [CLI reference](cli-reference.md). `novafabric-hpc-hub` is documented there
too, in [its own section](cli-reference.md#novafabric-hpc-hub).

## Maturity at a glance

| Component | Maturity | What works today |
|---|---|---|
| `novafabric-spool-forwarder` | **experimental** | Drains a local spool into a NATS JetStream stream. It publishes unsigned envelopes |
| `novafabric-verifier` | **experimental** | Checks the NovaSeal Ed25519 signature on one OTLP `ResourceLogs` batch offline |
| `novafabric-collector` | **experimental**, cannot run a pipeline | Loads and checks a config (`file:`, `env:`, `yaml:`); `--help`, `--version`, `components` and `print-config` work. With no receiver or exporter built in, a pipeline cannot start, see [below](#novafabric-collector) |
| `novaseal_batch_signer` processor (inside the collector) | **experimental** (OTel stability `Alpha`) | Signs batches with the local dev key; unit-tested, but no shipped binary can run it yet |
| `libnovaspool.so` (C ABI, `collector/pkg/cffi`) | **experimental** | Writes spool segments from C or Python; built by hand, not shipped |
| OCB build (`collector/ocb/builder-config.yaml`) | **experimental** | Builds a distribution with the NovaSeal processor, the `otlp` receiver, the `batch` processor and the `debug` and `otlp_grpc` exporters. CI builds and smoke-tests it; nothing publishes it ([details](#ocb-build-config)) |
| Hub signing of forwarded events | **future design** | Not implemented: nothing signs what the forwarder publishes |

None of these binaries ships in a release. There is no published image, package or
release tag for the `collector/` module yet; you build them from a checkout.

## How it fits together

```text
 compute node                                      cluster / service side
 ------------                                      ----------------------
 nova capture --emit-spool ─┐
 NovaPySpool (Python)       ├─► spool dir ─► novafabric-spool-forwarder ─► NATS JetStream
 libnovaspool.so (C ABI)   ─┘   <seq>.jsonl      (drain, publish, ack)       stream NOVA_EVIDENCE
                                checkpoint.json                              subjects nova.evidence.<run_id>
                                                                                    │
                                    consumers (experimental) ◄──────────────────────┘
                                    · nova collector rebuild --target DIR
                                    · novafabric.evidence_fabric.NATSJetStreamConsumer

 OTLP logs ─► novafabric-collector [novaseal_batch_signer] ─► exporter      (cannot run today)
 signed ResourceLogs batch file ─► novafabric-verifier ─► OK / INVALID       (offline)
```

1. **Spool (works today, experimental).** `nova capture --emit-spool` writes run-boundary
   EventEnvelope v1 records into the spool directory (`$NOVAFABRIC_SPOOL_DIR`, default
   `$NOVAFABRIC_HOME/spool`) through `NovaPySpool`. `NovaPySpool` uses `libnovaspool.so`
   when it can load it and a pure-Python writer with the same on-disk format when it
   cannot.
2. **Forwarder (experimental).** `novafabric-spool-forwarder` reads committed segments,
   publishes each event to `<subject-prefix>.<run_id>` on a JetStream stream, waits for
   the server's ack, then advances `checkpoint.json` and deletes the segment files it has
   fully forwarded. The envelopes are **unsigned**: compute nodes hold no signing key
   (the hub-sign design), and the hub that would sign them is not implemented.
3. **Consumers (experimental).** `nova collector rebuild` replays the stream from offset
   0 into per-run JSONL files. The `NATSJetStreamConsumer` class in
   `novafabric.evidence_fabric` pulls from the stream into an accumulator. No `nova`
   command starts that consumer for you. An event whose ingest fails is redelivered with
   a growing delay until its `NOVA_NATS_MAX_DELIVER`-th delivery (default 10), which is
   dead-lettered and terminated. When a batch's ingest fails, each failed event is retried
   once on its own first, so only the events that fail alone are redelivered or
   dead-lettered. During those retries the batch's messages are marked in progress, so
   JetStream does not redeliver them mid-retry; once the first two retries both fail with
   the same connection error, the rest are redelivered later without being tried, except
   an event on its last allowed delivery.

   An event the consumer cannot use is settled alone, so it never blocks the ones around it:
   one that is not a JSON object, lacks `run_id` or `event_type`, or has a field of the wrong
   type goes to the consumer's dead-letter list, with a warning that gives its `event_id` and
   `run_id` where it has them. A missing `traceparent` (`trace_id`, `span_id`) does not make an event unusable
   here. The list (`consumer.dead_letter`, counts in `consumer.stats`) is in memory only and
   holds 1000 entries; more are counted in `dead_letter_dropped`. The event itself stays in the
   stream, where `nova collector rebuild` still reads it, for as long as the stream keeps it.
4. **Signing and verification.** The `novaseal_batch_signer` processor signs OTLP batches,
   but the only binary that registers it (`novafabric-collector`) has no receiver or
   exporter to put it in a pipeline. `novafabric-verifier` checks a signed batch offline.

**Stream name.** The evidence stream is `NOVA_EVIDENCE` on both sides: the forwarder
waits for its acknowledgement, and `nova collector rebuild` and `NATSJetStreamConsumer`
read it by default. The forwarder creates it only with `--create-stream`.
The subject filter is `nova.evidence.>`. Change the forwarder's name with `--stream` or
`NOVAFABRIC_SPOOL_STREAM`, and the consumers' with `--stream` or `NOVA_NATS_STREAM`; set
both to the same value. Changed in v0.110.0: up to v0.109.0 the Python consumers defaulted to
`nova-evidence`; from v0.110.0 the default is `NOVA_EVIDENCE` (see
CHANGELOG `[0.110.0]`). If you created a stream by that name yourself and relied on the old
default, set `NOVA_NATS_STREAM=nova-evidence`. A consumer whose stream does not exist stops
with an error that names the stream, `NOVA_NATS_STREAM` and the `NOVA_EVIDENCE` default:
`nova collector rebuild` prints `✗ JetStream stream '<name>' does not exist on the NATS
server ...` and exits 1, and `NATSJetStreamConsumer.start()` raises
`EvidenceStreamNotFoundError`. Neither falls back to another stream.

## What the accumulators store of an event

*(Experimental.)* `DuckDBAccumulator` and `ClickHouseAccumulator` read an event the same way, into
the table `capsule_events`. An event is either flat, as `POST /capsule` takes it, or an Event
Envelope v1, which `nova capture --emit-spool` writes. A flat field wins when an event has both.

| Stored | Flat event | Envelope |
|---|---|---|
| Tenant | `tenant` | `tenant_id` |
| Time | `ts` | `started_at` |
| Model | `model_id` or `model` | `payload.model_id` or `payload.model` |
| Tool | `tool_name` | `payload.tool_name` |
| Tokens | `tokens_in`, `tokens_out`, `tokens_total` | `payload.input_tokens`, `payload.output_tokens`, or the same two in `payload.usage` |

The payload is read for model calls (`model_call`, `ModelCallCompleted`, `ModelCallFailed`) and
tool calls (`tool_call`, `ToolCallCompleted`, `ToolCallFailed`) only. A time that cannot be read is
replaced by the time of ingestion, with a warning. DuckDB has no column for `tokens_total` alone.

A captured model call whose counts are not the whole of what it used, such as a stream that was cut,
has `payload.usage_incomplete: true`. DuckDB stores its counts and marks the row as incomplete, so
reports count the call in `calls_without_tokens` and `calls_without_usage`. ClickHouse has no column
for the mark. An event without the field, which includes every one from an earlier version, is read
as before.

**Whose event it is.** These can say it, in this order:

1. **The event**, in `tenant` or `tenant_id`. It is a claim by whoever sent it. `nova capture` has no
   setting for it and writes `tenant_id: null`.
2. **The identity the collector authenticated.** Only `POST /capsule` has one. It stamps its tenant
   on every event and refuses an event that names another one with `403`, so a claim never overrides
   it. A NATS message does not say who published it, so the consumers have no such identity.
3. **The operator**, with `NOVA_COLLECTOR_TENANT` on the host that runs the consumer: this deployment
   has one tenant, and this is its name. Nothing is set on the hosts that capture.
4. **Nothing said, one tenant:** the tenant `default`, which `POST /capsule`, `nova serve` and the
   cost store use too.

When two of them disagree, the event is not stored for either. `NATSJetStreamConsumer` and
`EventQueueConsumer` therefore store an event as follows:

| Setting of the consumer | The event names no tenant | The event names `beta` |
|---|---|---|
| None | `default` | `beta`, and the assumption of one tenant ends (below) |
| `NOVA_COLLECTOR_TENANT=acme` | `acme` | `(unknown)` |
| `NOVAFABRIC_SERVE_TENANCY=multi` | `(unknown)` | `beta` |

- **One tenant:** set nothing, or give it a name with `NOVA_COLLECTOR_TENANT`. Give `nova serve` the
  same value: its cost report is that of this tenant.
- **Several tenants on one stream:** set `NOVAFABRIC_SERVE_TENANCY=multi` for the consumer (`nova
  serve` itself does not start with it). Without it, the consumer stores events without a tenant for
  `default` until an event names another tenant. It then logs a warning and stores the later ones,
  and those of the same batch, under `(unknown)`. The earlier ones stay under `default`, and a
  restarted consumer begins again.
- **Several tenants, each with its own stream:** run one consumer for each, with its
  `NOVA_COLLECTOR_TENANT`. This also covers captured events, which name no tenant.

**The tenant `(unknown)`.** An event is stored under it, with a warning that gives the number of such
events, when it names no tenant and nothing else says it, or when two sources differ. No tenant's
usage or cost contains it. `store.query_cost_report("(unknown)", start, end)` reports it. Do not give
a tenant this name. Lineage edges follow the same rules. An accumulator that your own code calls
directly reads the event only, not the settings.

In its cost report from a DuckDB store, `nova serve` gives the number of model calls left out as
`unknown_tenant_calls`, and those under `default` as `default_tenant_calls` when
`NOVA_COLLECTOR_TENANT` names another tenant. `ClickHouseAccumulator.aggregate_cost_report(since, tenant="acme")` reports
one tenant; without `tenant`, it and `nova insights --cost-db` add all tenants together, `(unknown)`
included.

**Cost of captured calls.** The envelope has the token counts of a call, but not its cached tokens
or a cost the provider reported. `query_cost_report` therefore prices all input tokens at the full
input price. `nova cost estimate` reads the capsule, which has both.

### Events stored up to v0.122.0

Both accumulators read the flat fields only. Each envelope was stored under the tenant `default`,
at the time of ingestion, without its model, tool or tokens, and without a warning. So its tokens
and cost are missing from every report (a model call among them can show only as a call of the model
`(unknown)`, with no tokens), `default` holds events of other tenants, and a selection by
time or tenant (a report, an export, a deletion) takes the wrong rows. The `run_id` and
`event_type` are right. These rows are not changed for you.

To find them in DuckDB (in ClickHouse, use `model_id IS NULL AND tool_name IS NULL` instead of the
two comparisons with `''`):

```sql
SELECT event_type, count(*) AS events, count(DISTINCT run_id) AS runs, min(ts), max(ts)
FROM capsule_events
WHERE tenant = 'default' AND model = '' AND tool_name = ''
  AND event_type IN ('RunStarted', 'RunCompleted', 'RunFailed', 'RunAborted',
                     'ModelCallCompleted', 'ModelCallFailed',
                     'ToolCallCompleted', 'ToolCallFailed')
GROUP BY event_type;
```

Run it before you store events with a newer version: from then on, a run event (`RunStarted` and
the others) of a tenant that is really named `default` matches as well.

`nova collector rebuild` does not correct them: it writes files and does not open a database. The
stream still has the original events, for as long as it keeps them, so you can fill a **new**
database from those files. Do not fill the old one: its rows stay, and the events would be there
twice.

```bash
nova collector rebuild --target ./rebuilt
```

```python
import asyncio
import json
from pathlib import Path

from novafabric.evidence_fabric import DuckDBAccumulator, EventQueueConsumer


async def refill(partitions: Path, database: Path) -> None:
    store = DuckDBAccumulator(database)
    consumer = EventQueueConsumer(store)
    await consumer.start()
    for partition in sorted(partitions.glob("*.jsonl")):
        if partition.stem == "_unattributed":  # no run_id: they cannot be stored
            continue
        with partition.open(encoding="utf-8") as lines:
            for line in lines:
                await consumer.publish(json.loads(line))
    await consumer.stop()
    print(consumer.stats)  # "errors" and "dead_letter" must be 0


asyncio.run(refill(Path("rebuilt"), Path("evidence-new.duckdb")))
```

For ClickHouse, create an empty database, name it in `NOVA_CLICKHOUSE_DB`, and use
`ClickHouseAccumulator()` as the store. The settings above decide the tenant here too.
When the stream no longer has the events, delete the rows found above, or leave them: no report
counts them as a call.

## Building

You need Go 1.27.0 or newer (see `collector/go.mod`).

```bash
cd collector
CGO_ENABLED=0 go build -o bin/novafabric-spool-forwarder ./cmd/novafabric-spool-forwarder
go build -o bin/novafabric-collector       ./cmd/novafabric-collector
go build -o bin/novafabric-verifier        ./cmd/novafabric-verifier

# libnovaspool needs cgo and a C toolchain
go build -buildmode=c-shared -o ../lib/libnovaspool.so ./pkg/cffi/
```

`make build` in `collector/` builds the collector, the verifier and the hub stub, but not
the spool forwarder or `libnovaspool`. The `collector-ci` workflow builds the same three.

---

## novafabric-spool-forwarder

**experimental.** Drains the local event spool and publishes each EventEnvelope v1
record to a NATS JetStream stream. Source: `collector/cmd/novafabric-spool-forwarder`.

```bash
# On an HPC compute node: 127.0.0.1:4222 is the leaf node, the stream is the hub's.
# The password is in the URL, so it goes in the environment (deploy/hpc/README.md §2d).
export NOVA_NATS_URL="tls://nova-forwarder:$NOVA_LEAF_PASSWORD@127.0.0.1:4222"
novafabric-spool-forwarder --spool /var/spool/novafabric --nats-ca /etc/nats/tls/local.crt

# A single NATS server with TLS that is itself the destination
novafabric-spool-forwarder --spool /var/spool/novafabric --create-stream \
  --nats tls://nats.example:4222 --nats-ca ca.crt
```

Flags use Go's `flag` package, so `-spool` and `--spool` are the same flag.

| Flag | Default | Env var | Description |
|---|---|---|---|
| `--spool DIR` | — (required) | `NOVAFABRIC_SPOOL_DIR` | Spool directory to drain. Created (mode 0750) if missing |
| `--nats URL` | `tls://127.0.0.1:4222` | `NOVA_NATS_URL` | NATS server URL; `tls://` only. A URL with a user, password or token is accepted from the variable and refused on the command line |
| `--nats-ca FILE` | the system's CA certificates | `NOVAFABRIC_SPOOL_NATS_CA` | PEM file the server's certificate is verified against |
| `--stream NAME` | `NOVA_EVIDENCE` | `NOVAFABRIC_SPOOL_STREAM` | JetStream stream that must acknowledge each event |
| `--hub-domain D` | `nova-hub` (empty with `--create-stream`) | `NOVAFABRIC_SPOOL_HUB_DOMAIN` | JetStream domain the acknowledgement must name; `nova-hub` is what the HPC hub reference config declares. `--hub-domain=` turns the check off, which is safe only when `--nats` is the server that holds the stream |
| `--create-stream` | off | `NOVAFABRIC_SPOOL_CREATE_STREAM` | Create `--stream` at start to cover `<subject-prefix>.>`. A stream that already exists keeps its settings (limits, retention, replicas); its subjects gain `<subject-prefix>.>` only when none already covers it. The forwarder never changes an existing stream's limits: set them with your NATS tooling, for example `nats stream edit NOVA --max-age 72h --max-bytes 10GB`, and they survive every forwarder restart. Only for a single NATS server that is the destination. Never on a leaf node: its own stream would acknowledge events the hub never received. The forwarder refuses to start (exit `1`, spool untouched, stream unchanged) on a stream that can acknowledge an event and not keep it: interest retention, a per-subject message limit, or memory storage. It checks this at start only, and only with this flag: without it, confirm the stream yourself with `nats stream info` |
| `--subject-prefix P` | `nova.evidence` | `NOVAFABRIC_SPOOL_SUBJECT` | Each event goes to `<P>.<run_id>`; an event with no `run_id` (spelled exactly so), or a `run_id` that is not one NATS subject token (it contains a space, control character, `.`, `*` or `>`, or is over 256 bytes), goes to `<P>.unknown` |
| `--interval D` | `500ms` | — | Pause between drain passes (Go duration: `500ms`, `2s`). Must be positive |
| `--max-events N` | `1000` | — | Most events read and published in one pass. Must be positive |
| `--drain-until-empty` | off | — | Job-end mode (experimental): run drain passes until the spool is empty, then exit `0`. It stops early at `--max-passes`, `--drain-timeout` or `--max-drain-bytes`, keeps the events it did not forward and exits `3`. It also exits `3` when the spool holds `*.unreadable` segments, or a complete event its writer was killed before committing (a `*.jsonl.staged` file; a drain started 5 minutes after it was written sends it). It never deletes the spool, and it does not stay resident |
| `--max-passes N` | `100` | — | Job-end mode only: most drain passes. Must be positive |
| `--drain-timeout D` | `60s` | — | Job-end mode only: wall-clock limit for the whole drain (Go duration: `45s`). Checked between passes, so a pass already running finishes first; if something kills it instead, what it committed is kept. Must be positive |
| `--max-drain-bytes N` | `0` (no limit) | — | Job-end mode only (experimental): stop before the event that would take what this drain sent over `N` bytes of events. At least one event is sent, so repeated drains always empty the spool. Must not be negative. The Slurm epilog sets it to 256 MiB for a job that is not root's |
| `--run-as UID:GID[,GID...]` | off | — | Linux only, and only when root starts the forwarder (experimental): become this user, with these groups (the primary one first; `id -G` prints them), for good, before the spool is touched. For a spool that belongs to another user. The user's other processes cannot read the NATS password from the forwarder. The user must be able to read the `--nats-ca` file. User `0` is refused. This process writes no core file and takes at most 4 processors and 192 MiB of memory on top of what it starts with (it ends with exit `2` there; Linux 4.7 or newer; in a build with cgo the stacks of new threads count, so keep `ulimit -s` at 8 MB or build with `CGO_ENABLED=0`), and a spool of more than 500,000 files is an error (exit `1`, spool kept) |

The job-end mode is what the Slurm epilog runs before it stops the leaf, as the job's user (see
[`deploy/hpc/README.md`](../deploy/hpc/README.md)); the epilog bounds it again with `timeout` and
never fails the node over it.

A zero or negative `--interval` or `--max-events` is a usage error: it is refused right after
the flags are parsed, before the spool is opened or NATS is contacted, with exit `2`, an
`error:` line naming the option, and the usage text.

A flag given on the command line overrides its environment variable.

The server URL must start with `tls://` (each one, in a comma-separated list), and the server's
certificate must verify, before the forwarder sends it a password or an event. This matters on a
compute node, where any user can listen on the leaf node's port while the leaf is down. The
forwarder has no option for an NKey or a client certificate; a user and password go in
`NOVA_NATS_URL` (percent-encode `/`, `?` and `#`), and it does not log them: a failed connect
with a credential in the URL reports a fixed reason, not the library's error text. It cannot use the client port of the HPC hub
reference config ([`deploy/hpc`](../deploy/hpc/README.md)); on a compute node it publishes to
the local leaf node, which relays to the hub.

The forwarder has no spool size flag. The spool's size bound is enforced only when an
event is written, and the forwarder only reads, so the earlier `--max-bytes` flag bounded
nothing; it was removed before any collector binary was released. Giving it is now a usage
error (exit `2`).

**Other environment.** `NOVA_DLQ_DIR` set to a path makes the spool open a dead-letter
directory there (created at start). The forwarder never writes to it, because only a
spool *write* routes an event to the dead-letter queue. `NOVAFABRIC_HPC_STORAGE` is read by
the NATS leaf-node code in the same Go package (`collector/internal/hpc`); the forwarder
never calls that code, so the variable has no effect on it. The same is true of
`NOVA_LEAF_PASSWORD`, the leaf node's own setting: the forwarder gets the password in
`NOVA_NATS_URL`.

**Behaviour.**

- Each pass reads up to `--max-events` events and publishes them one by one. Each publish
  waits up to 5 s for an acknowledgement and accepts it only from `--stream`, in the domain
  `--hub-domain` when one is set, and only on the reply subject of that publish: its inbox
  and 128 random bits drawn for it. An acknowledgement another node has the hub send to the
  inbox does not count; root on the node, or whoever holds the leaf node's local password or
  key, can still forge one (`deploy/hpc/README.md` §1). What it guarantees is that stream's
  configuration: with the HPC hub reference config and file storage, the event has been
  flushed to the hub's disk.
- The checkpoint advances only past acknowledged events, about once a second within a pass and
  at its end. A process killed in a pass sends again only what followed the last advance, so a
  drain that is always cut short still gets further each time. If an event is not acknowledged
  (the hub is unreachable, the stream is missing or full, the subject is refused, or another
  stream answered), the process exits `1` without advancing further. After a restart the spool
  resumes from the first unacknowledged event, so delivery is at least once, not exactly
  once, and consumers should deduplicate by `event_id`.
- **An event over a size limit does not stop the rest.** When the server (`max_payload`) or the
  stream (`max_msg_size`) says an event is too large, no retry can succeed. The forwarder keeps
  the event as `refused-<digest>.unreadable` in the spool directory, logs a warning with the file
  and the reason, advances past it and goes on. Before, it exited `1` at that event on every
  restart, and nothing behind it was sent. Every other refusal still stops it as above, because it
  may pass. If the file cannot be written (a full disk), the event stays the next one to send.
  The forwarder knows the limit of the server it is connected to and what the stream answers;
  a limit that shows only as a missing acknowledgement still stops it.
- **One forwarder drains a spool directory at a time.** It holds an exclusive `flock` on
  `forwarder.lock` in that directory until it ends, and a second one exits `4` before it reads
  or sends anything. The kernel releases the lock when the process ends, also on `SIGKILL`.
  How far the lock reaches depends on the filesystem:

  | Spool on | A second forwarder is refused |
  |---|---|
  | A local disk or `tmpfs` | Always |
  | NFS | From any node, when the mount uses the server's lock service. With `nolock` or `local_lock=flock` (or `all`), only on the same node |
  | Lustre | From any node with the client mount option `flock`; only on the same node with `localflock` |
  | A filesystem that refuses `flock` | Never: the forwarder logs a warning and drains without a lock, because stopping would leave every event there unsent |

  Where the lock does not reach, a forwarder still refuses to move `checkpoint.json` back: it
  exits `1`, and a restart reads from the newer position. That check and the write are two
  steps, so it narrows the race and does not close it. On such a filesystem give each node its
  own spool directory. The NFS and Lustre rows describe the Linux clients; NovaFabric's tests
  run on a local disk only.
- **What it reads is bounded.** Whoever owns the spool can put anything there. The forwarder opens
  regular files only, never a symbolic link, a FIFO or a device (the spool directory itself may be
  reached through a link). It reads events in batches of at most 16 MiB, however large a segment or
  `--max-events` is, and a `checkpoint.json` over 4 KiB is an error. Of many warnings of one kind it
  logs the first five and a count.
- **A full disk.** `checkpoint.json` is replaced through a temporary file, which needs free
  space. If there is none, the forwarder deletes the older segments the stream has already
  acknowledged and tries once more. If that does not help (the acknowledged events are all in
  one segment, or something else takes the space), it exits `1`, and each restart sends the last
  events again until there is space. No unacknowledged event is deleted. A forwarder that starts
  on a full disk needs no space for its lock, and first deletes the acknowledged segments an
  earlier one left.
- A segment it cannot open or read (permissions, a failing disk, not a regular file) is left as it is: the
  forwarder delivers what comes before it and exits `1`, on every restart until the file can be
  read. A segment that cannot be renamed aside stops it the same way.
- Each publish carries a JetStream message id, the SHA-256 of the event bytes, so the
  server stores a re-published event once if it arrives within the stream's duplicate
  window (JetStream default: 2 minutes). A restart that takes longer still produces a
  duplicate, and the DuckDB and ClickHouse accumulators do not remove it.
- Connecting to NATS (and, with `--create-stream`, creating the stream or adding its subject, with a
  10 s timeout) happens once at start. An unreachable server is an exit `1`, not a retry
  loop.
- SIGINT or SIGTERM stops it after the current pass, with exit `0`.
- Nothing in `deploy/` installs it as a service. Run it under a supervisor that restarts
  it on a non-zero exit (systemd `Restart=on-failure`, a Kubernetes container, and so on). Those also restart on a
  usage error (exit `2`); with systemd add `RestartPreventExitStatus=2` to stop that.

**Exit codes.**

| Code | Meaning |
|---|---|
| `0` | Stopped cleanly on SIGINT/SIGTERM; also `-h` / `--help` |
| `1` | The spool could not be opened, NATS was unreachable, the stream could not be created or was refused (`--create-stream`), a spool read failed, an event was not acknowledged, or the forwarder could not become the user of `--run-as` (the spool is then unchanged) |
| `2` | Usage error: no spool directory (neither `--spool` nor `NOVAFABRIC_SPOOL_DIR`), a zero or negative `--interval` or `--max-events`, a server URL that is not `tls://`, a credential in `--nats`, a malformed `--run-as`, or an unknown flag. Also what the Go runtime exits with when a forwarder with `--run-as` reaches its memory limit |
| `3` | Job-end mode only (`--drain-until-empty`): events are left unsent, because a pass, time or byte limit stopped the drain, or the spool holds `*.unreadable` files (unreadable segments, and events the destination refused for their size) or a complete event its writer never committed (`*.jsonl.staged`). They stay in the spool |
| `4` | Another forwarder is draining the spool directory. Nothing was sent, and the spool is unchanged |

**Files** (in the spool directory):

| File | Written by | Meaning |
|---|---|---|
| `<seq>.jsonl` | the spool writers | One committed segment: a 16-byte header (writer PID, 64-bit sequence, complete flag, version 1, little-endian) followed by JSONL events. `<seq>` is 20 zero-padded digits |
| `<seq>.<pid>.<random>.jsonl.staged` | the spool writers | An event being written. A writer that is killed leaves it, and no other writer touches it. When the forwarder starts, a staged file older than 5 minutes is committed if its header says the write completed (under the next free `<seq>` if its own is taken), and deleted if the write did not complete. One the forwarder cannot read or commit is kept, with a warning. Forwarders up to v0.122.0 do not know this name: they neither send nor delete the file, and a newer one sends it |
| `<seq>[.<pid>].jsonl.tmp` | spool writers up to v0.122.0 | The same, under the old name. The forwarder still recovers it |
| `checkpoint.json` | the forwarder | The last acknowledged sequence and offset |
| `forwarder.lock` | the forwarder | Empty. The running forwarder holds a lock on it and on the spool directory; it stays when the forwarder ends. If the disk has no room for the file, the lock on the directory is the only one (over NFS that one does not hold between nodes). Do not delete it while one runs: a second one could then start |
| `<seq>.jsonl.<unix-nanos>.unreadable` | the forwarder | A committed segment whose content it cannot take (unknown header version, unfinished header, a line over 1 MiB). It is renamed aside with a warning that names it, and **its events are not forwarded** (of a segment with thousands of events, those before the bad line may have been). Nothing deletes it, and its bytes count toward the spool's size bound, so enough of them make writers drop new events. To re-send one after fixing it, move it into an **empty** spool directory as `<seq>.jsonl`; renamed back in place after the checkpoint has passed it, it counts as acknowledged and is deleted unsent |
| `refused-<digest>.unreadable` | the forwarder | One event the server or the stream refused because it is over a size limit, stored as a segment of its own. **It was not forwarded**, nothing deletes it, and it counts toward the size bound like the file above. To send it, raise the limit and move the file into an **empty** spool directory as `00000000000000000000.jsonl` |

---

## novafabric-collector

**experimental, and it cannot run a pipeline today.** An OpenTelemetry Collector
distribution (`go.opentelemetry.io/collector/otelcol`) that registers the
`novaseal_batch_signer` processor. Source: `collector/cmd/novafabric-collector`.

What the binary registers:

- **Components:** the `novaseal_batch_signer` processor only. No receivers, exporters,
  connectors or extensions.
- **Config providers:** `file:`, `env:` and `yaml:`. A `--config` value without a scheme
  is a file path. `${NAME}` in a config expands from the environment. There is no
  `http:` or `https:` provider, so loading a config never touches the network.
- **Service telemetry:** the collector's own logs go to stderr as JSON. Internal metrics
  and traces are discarded: no metrics port is opened and nothing is sent anywhere. (The
  [OCB build](#ocb-build-config) is different: it serves internal metrics on
  `localhost:8888`.)

So `--config` and `validate` read the file and check every section they know. Because a
pipeline needs a receiver and an exporter, a config that defines one is rejected with
`unknown type`, and a config without one fails with `no receiver configuration specified
in config`; both exit `1`. The reference config in `deploy/k8s/configmap-collector.yaml`
fails the same way (`otlp`, `batch` and `kafka` are not built in, and
`service::telemetry::metrics` is not accepted). For a smoke test of the config loader
and the service lifecycle, the upstream feature gate `service.AllowNoPipelines` lets it
start with no pipelines; a Go test (`TestCollectorStartsAndShutsDownWithNoPipelines`)
starts and stops the collector this way:

```bash
novafabric-collector --help
novafabric-collector --version        # novafabric-collector version 0.1.0
novafabric-collector components       # novaseal_batch_signer (logs: Alpha); providers env, file, yaml
novafabric-collector validate --config collector.yaml
novafabric-collector --feature-gates=service.AllowNoPipelines --config collector.yaml
```

**Flags and subcommands** (provided by the upstream `otelcol` command):

| Flag / subcommand | Default | Description |
|---|---|---|
| `--config URI` | — | Config location; repeat it to merge several. A bare path, or a `file:`, `env:` or `yaml:` URI |
| `--set KEY=VALUE` | — | Override one property of a component that the config defines |
| `--feature-gates LIST` | upstream defaults | Comma-separated feature gates; prefix `-` to disable |
| `-v`, `--version` | — | Print the version |
| `-h`, `--help` | — | Print help |
| `components` | — | List the components built in |
| `validate --config URI` | — | Check a config without running it (exits `1` for any pipeline, as above) |
| `print-config`, `featuregate`, `completion` | — | Upstream helpers |

**Exit codes:** `0` on success (help, version, components, a clean shutdown); `1` on any
error, including a config that fails to load or validate.

**`service::telemetry` options:**

| Option | Default | Effect |
|---|---|---|
| `logs::level` | `info` | `debug`, `info`, `warn` or `error`. Any other value fails `validate` |

Any other key under `service::telemetry` (for example `metrics`) is rejected when the
config loads.

**`novaseal_batch_signer` options** (`processors:` section of the config):

| Option | Default | Effect |
|---|---|---|
| `local_wal` | `false` | Sign with the local dev key (see [The dev key](#the-dev-key)). The only signer that works today |
| `fail_open` | `false` | `false`: with no signer the processor refuses to start, and a batch that fails to sign is refused: the client may retry it, except one that cannot be encoded (a string that is not valid UTF-8), which it must drop. `true`: batches go out unsigned, with a warning at start |
| `keystore_endpoint` | — | **planned**, not usable: a set value makes the processor refuse to start, because the KMS keystore needs an mTLS client certificate the config has no fields for |
| `timeout` | `5s` | Deadline for signing one batch. Must be greater than 0: `0` or a negative value fails `validate` (it does not mean "no timeout") |
| `send_batch_size` | `1000` | Accepted, no effect yet |
| `cache_ttl` | `5m` | Accepted, no effect yet |
| `key_rotation_interval` | `1h` | Accepted, no effect yet |

The Go KMS keystore behind `keystore_endpoint` (`novaseal.NewKeystore` in
`collector/pkg/novaseal`, used by no binary yet) refuses a negative `CacheTTL` or
`RotationInterval` when it is constructed, before contacting the KMS; zero means the default
(5 minutes, 1 hour). It also refuses an endpoint, or a redirect, that is not `https://`, because
the KMS answers with the private key; `http://` is accepted only on a loopback address.

The processor drops log records whose JSON body carries an `envelope_version`, or whose
attributes carry a `nova.envelope_version`, other than `"1"`, then writes the signature into the resource attributes `nova.batch.signature`
(base64 Ed25519) and `nova.batch.signing_key_id`.

**Metrics.** The processor records `nova_batch_sign_latency_seconds` and
`nova_invalid_envelope_version_total` in the Go Prometheus default registry
(`collector/pkg/metrics`). Its `observed_version` label is the rejected version when that is
one to three digits, else `other`. No binary serves that registry over HTTP today, and
`nova_batch_sign_errors_total` and `nova_collector_forwarded_events_total` are defined
but not incremented by any binary.

**Environment.** `NOVAFABRIC_ENV` set to `production` or `prod` (any letter case, surrounding
whitespace ignored) makes `local_wal: true` refuse to start, with `fail_open: true` too. This build
has no production signer: set `local_wal: false` and `fail_open: true` to forward unsigned. Any other
value, or none, lets the dev key sign with a warning. `NOVAFABRIC_ENVIRONMENT`, the label
`nova capture` records, is a different variable and has no effect here.
`HOME` locates the dev key. `${NAME}` (or `${env:NAME}`) in a config expands from the
environment when the config loads.

---

## novafabric-verifier

**experimental.** Verifies the NovaSeal Ed25519 signature on one OTLP `ResourceLogs`
batch, offline: no network and no KMS. Source: `collector/cmd/novafabric-verifier`.

```bash
novafabric-verifier --batch batch.pb --pubkey signer-public.pem --key-id <key-id>
novafabric-verifier --batch batch.pb --local-wal
```

| Flag | Default | Description |
|---|---|---|
| `--batch FILE` | — (required) | One serialized OTLP `ResourceLogs` protobuf message (not a `LogsData` or export request) that carries the `nova.batch.signature` and `nova.batch.signing_key_id` resource attributes |
| `--pubkey FILE` | — | PEM Ed25519 public key: the standard SPKI `PUBLIC KEY` encoding, or a raw 32-byte body. Needs `--key-id` |
| `--key-id ID` | — | Key ID the batch must carry in `nova.batch.signing_key_id`; required with `--pubkey` |
| `--local-wal` | `false` | Verify with the local dev key instead (see [The dev key](#the-dev-key)). Wins if `--pubkey` is also given |

One of `--pubkey` or `--local-wal` is required.

**How it checks.** It removes the two signing attributes, sorts the resource and
log-record attributes by key, marshals the message with deterministic protobuf encoding,
and checks the Ed25519 signature over those bytes. A batch altered after signing, a
missing attribute, a wrong key, or a key ID that differs from the one in the batch all
give `INVALID`.

**Output** (stdout):

```text
OK key_id=<id>
INVALID key_id=<id> error=<reason>
```

The key ID is read from the batch being checked, so it is untrusted. One that holds a space
or a non-printable character (a newline, for example) is printed Go-quoted
(`key_id="x\nOK key_id=y"`), and so is a `<reason>` that holds a non-printable character.
A batch therefore cannot add a line (such as a forged `OK`) or a field to the output.
Ordinary key IDs are printed unchanged.

**Exit codes.**

| Code | Meaning |
|---|---|
| `0` | The signature verifies |
| `1` | It does not, or the batch or key file could not be read or parsed |
| `2` | Usage error: `--batch` missing, neither `--pubkey` nor `--local-wal`, `--pubkey` without `--key-id`, an unknown flag, or `-h` / `--help` |

**Environment.** `HOME` locates the dev key for `--local-wal`;
`NOVAFABRIC_ENV` set to `production` or `prod` (any letter case) makes `--local-wal` refuse to run
(exit `1`); use `--pubkey` and `--key-id` there.

### The dev key

`--local-wal` (verifier) and `local_wal: true` (processor) use the same local key store,
`collector/pkg/novaseal/keystore_local_wal.go`. It is meant for development only.

- The key lives in `$HOME/.novafabric/dev-keys/dev-key.pem` (directory mode 0700, file
  mode 0400); its key ID is in the `Nova-Key-ID` PEM header. A `<key-id>.pem` from an earlier
  version is still used. Exactly one `*.pem` file may be there; with more than one, both tools fail.
- If the directory holds no key, **a new one is generated**. For the verifier that means
  the check runs against a fresh key and prints `INVALID`. Verify on the machine, and
  under the same `HOME`, that signed the batch.
- Every use logs `USING LOCAL DEV KEY — NOT FOR PRODUCTION`.

---

## libnovaspool

**experimental.** A C shared library (`go build -buildmode=c-shared`, source
`collector/pkg/cffi/exports.go`) that writes spool segments in the same format as the Go
spool, so a C or Python program can feed the forwarder without running a Go process. It
is not shipped in any package; build it yourself (see [Building](#building)).

| C function | Returns | Description |
|---|---|---|
| `int SpoolWrite(const char *spool_dir, const char *event_json, int event_len)` | `0` / `-1` / `-2` (spool full) | Commits one event as a new `<seq>.jsonl` segment. The directory is created if missing. The sequence starts above every committed segment and the forwarder's checkpoint, and the commit uses `link(2)`, so two writers never replace each other's segment |
| `int SpoolWriteBounded(…, long long max_bytes)` | `0` / `-1` / `-2` | `SpoolWrite` with an explicit byte bound; `max_bytes <= 0` uses the environment's |
| `unsigned long long SpoolRefusedCount(void)` | count | Writes this process refused because a spool was full |
| `int SpoolDrain(const char *spool_dir)` | `0` | No-op: each `SpoolWrite` is already durable when it returns |
| `char *SpoolLastError(void)` | string | The last error message, in a newly allocated C string the caller must `free()`. Safe to call from several threads, but the message is process-wide: with concurrent writers it may belong to another call |

Both writers refuse an event over 1,044,480 bytes (1 MiB less 4 KiB; `SpoolWrite`
returns `-1`, `NovaPySpool` raises `EventTooLargeError`), because with the publish headers
it would not fit NATS' default 1 MiB payload limit. `SpoolWrite` also returns `-1` for a
negative length. Both also refuse an
event with an embedded newline (`SpoolWrite` returns `-1`, `NovaPySpool` raises
`ValueError`), because a segment holds one event per line; one trailing newline is
accepted. `SpoolWrite`
enforces no segment-count bound. The pure-Python `NovaPySpool` writer does
(`max_files`, default 10 000, raises `SpoolFullError`); with the library loaded, that
bound is not applied.

**Byte bound — experimental.** `SpoolWrite` and `NovaPySpool` keep the committed and
set-aside segments of a directory under `NOVAFABRIC_SPOOL_MAX_MB` (MiB, default `256`,
minimum `16`; `NovaPySpool(max_mb=…)` overrides it). The library reads the variable as it
was when loaded. A write that would cross the bound first evicts acknowledged segments,
oldest first; if that leaves no room it is refused (`SpoolWrite` returns `-2`,
`NovaPySpool` raises `SpoolBytesFullError` and counts it in `refused`). An unforwarded
segment is never removed, nor is one the forwarder has sent only in part or one that cannot
be read. The writers keep a running total and recount at most once a
second, so several processes sharing a directory can overshoot by what they write in that
second, and a full spool notices freed room within a second. `NovaPySpool` uses the
pure-Python writer if the loaded library predates `SpoolWriteBounded`. The Go
dead-letter queue (`NOVA_DLQ_DIR`) is **not** bounded.

**Python loader** (`novafabric.collector_cffi.spool`). It looks for the library at
`$NOVA_LIBSPOOL_PATH`, then `<repo>/lib/libnovaspool.so`, then on the dynamic linker
path. If none loads, `NovaPySpool` falls back to the pure-Python writer.

---

## OCB build config

**experimental.** `collector/ocb/builder-config.yaml` is an OpenTelemetry Collector
Builder (OCB) config for a fuller distribution, `novafabric-collector-ocb`. It contains:

| Kind | Components |
|---|---|
| Receivers | `otlp` |
| Processors | `batch`, `novaseal_batch_signer` |
| Exporters | `debug`, `otlp_grpc` (module `otlpexporter`) |
| Extensions | `zpages` |
| Config providers | `env:`, `file:`, `yaml:` (no `http:`/`https:`, as in `novafabric-collector`) |

It has no `kafka` exporter. The NovaSeal processor is imported through the public
package `collector/pkg/novasealbatchsigner`, because Go does not let the generated module
import `collector/internal/`. The processor behaves as in
[`novafabric-collector`](#novafabric-collector), with the same options.

Build it from `collector/`; the binary is written to `collector/ocb/build/` (ignored by
git):

```bash
cd collector
go install go.opentelemetry.io/collector/cmd/builder@v0.167.0
builder --config ocb/builder-config.yaml
./ocb/build/novafabric-collector-ocb components
```

**Versions.** The builder version and every upstream module in the config follow
`collector/go.mod`: `v0.x` modules match `go.opentelemetry.io/collector/otelcol`
(`v0.167.0`), `v1.x` modules match `go.opentelemetry.io/collector/confmap` (`v1.73.0`).
A Go test (`TestBuilderConfigVersionsMatchGoMod` in `collector/pkg/novasealbatchsigner`)
fails when the config, the builder pin in `.github/workflows/collector-ci.yml` and
`go.mod` disagree, so bump them together (`make ocb-sync`, below).

Dependabot's `gomod` entry for `/collector` (`.github/dependabot.yml`, weekly) puts every
`go.opentelemetry.io/collector*` module in its own `otel` group, so one OpenTelemetry release
arrives as one pull request. That pull request bumps only `collector/go.mod` and `go.sum`; it
does not read the OCB config or a `go install` line, so it fails `Unit Tests` on that test until
the rest follows. One command, run from the repository root on the Dependabot branch, does that:

```bash
make ocb-sync                       # rewrite the files below from collector/go.mod
python3 scripts/ocb_sync.py --check # list the drift and exit 1, writing nothing
```

`make ocb-sync` runs `scripts/ocb_sync.py` (Python standard library only). The full set for one
OpenTelemetry release:

| File | What to change | Rewritten by `make ocb-sync` | Checked by the test |
|---|---|---|---|
| `collector/go.mod`, `collector/go.sum` | The OpenTelemetry modules (Dependabot does this) | no: source of truth | source of truth |
| `collector/ocb/builder-config.yaml` | Every `go.opentelemetry.io/collector/...` `gomod:` line: `v0.x` lines to the new `otelcol` version, `v1.x` lines to the new `confmap` version; the `builder@` command in the header comment | yes | yes (the `gomod:` lines) |
| `.github/workflows/collector-ci.yml` | `go install go.opentelemetry.io/collector/cmd/builder@<otelcol version>` in `Build Artifacts` (the only install of the builder) | yes | yes |
| This page | The `builder@` command in the build commands above | yes | no |
| This page | The two versions in the "Versions." paragraph above | no: update by hand | no |

Then build the distribution and run the smoke test below, so a change in the upstream
API or telemetry defaults shows up before CI.

**Telemetry.** Unlike `novafabric-collector`, this build uses the builder's default
telemetry factory (upstream `otelconftelemetry`): it serves internal metrics in Prometheus
format at `http://localhost:8888/metrics` by default, and `service::telemetry::metrics`
is accepted (for example `readers: [{pull: {exporter: {prometheus: {host: 0.0.0.0, port:
8888}}}}]`; the older `address:` key is rejected).

**CI and the smoke test.** The `Build Artifacts` job of `collector-ci.yml` builds it and
runs `collector/scripts/ocb-smoke.sh`, which checks that `components` lists
`novaseal_batch_signer`, validates and starts a minimal `otlp` → `debug` logs pipeline,
and reads `otelcol_*` metrics from its Prometheus endpoint on `127.0.0.1`. No workflow
publishes the binary or an image.

The script runs the same way locally, from `collector/` after the build. Its ports are
settings, so it can run next to another collector or anything else on the defaults:

| Variable | Default | Meaning |
|---|---|---|
| `OCB_BIN` | `./ocb/build/novafabric-collector-ocb` | Binary to test |
| `OCB_SMOKE_METRICS_PORT` | `8888` | Internal metrics port on `127.0.0.1` |
| `OCB_SMOKE_OTLP_PORT` | `44317` | OTLP gRPC receiver port on `127.0.0.1` |
| `OCB_SMOKE_PORT_WAIT` | `10` | Seconds to wait for a busy port to be freed |
| `OCB_SMOKE_START_TIMEOUT` | `30` | Seconds to wait for the metrics endpoint |

```bash
cd collector
OCB_SMOKE_METRICS_PORT=18888 OCB_SMOKE_OTLP_PORT=14317 bash scripts/ocb-smoke.sh
```

Before it starts the collector, the script checks both ports. If one still accepts
connections after `OCB_SMOKE_PORT_WAIT` seconds, it exits `2` with a message naming the
port and the variable that moves it, instead of letting the collector fail to bind or
reading metrics from whatever else serves that port. It also exits `2` for a value that is
not a port, the same port twice, or a missing binary, and `1` when a smoke check fails
(the collector's log is printed).

## See also

- [CLI reference: collector binaries](cli-reference.md#collector-binaries-phase-2--cluster-scale):
  the `nova`-side surfaces and `novafabric-hpc-hub`.
- [Warm capture daemon](warm-capture-daemon.md): where `--emit-spool` and the forwarder
  sit in the resident-emitter work.
- [Developer guide](developer-guide.md): building and testing the Go module.
