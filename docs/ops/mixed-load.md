# Mixed load: what gives first

**Status:** experimental. The script and its tests exist; no measurement with it is published
yet, and the report format may change.

`scripts/bench_mixed_load.py` puts a mixed load on a real `nova serve` and a real `nova server`
on one disposable Linux machine. It adds clients step by step until something gives, and then
compares everything stored with what each client was told.

Its numbers describe the machine that ran it, which also runs the clients. They are not a
capacity claim or a target. For seeded runs checked one by one without a server, see
[Synthetic workload](synthetic-workload.md).

## Run it

You need Docker with BuildKit, `openssl`, network access for the first build of the spool
forwarder, and the Python environment of this repository (`uv sync --all-extras`).

```bash
# A short run with the containers first, then the measurement
uv run python scripts/bench_mixed_load.py --out /var/tmp/mixed-pre \
    --levels 1,2 --seconds 3 --repeats 1 \
  && uv run python scripts/bench_mixed_load.py --out /var/tmp/mixed

# About a minute, two processes, no container: shows that the script works, measures nothing
uv run python scripts/bench_mixed_load.py --out /tmp/mixed-smoke --smoke

# The uploads come from four workspaces, which must stay apart
uv run python scripts/bench_mixed_load.py --out /var/tmp/mixed-spaces \
    --workspaces 4 --levels 4,8,16
```

`--out` must be empty or absent. The homes of both servers, the logs, every client's operations
and `report.json` go there; no other NovaFabric home is read or written. The containers have
random names, publish on loopback only and are removed at the end, also after Ctrl-C, `kill` or
a closed terminal. `kill -9` leaves them: remove the containers named `nf-mixed-*` yourself, and
end the two servers.

| Option | Default | Meaning |
|---|---|---|
| `--levels` | `1,2,4,8,16,32,64` | clients per lane at each step; each client is a process |
| `--seconds`, `--repeats` | `20`, `3` | windows per step; a rate is their median, shown with its range |
| `--min-gain` | `0.1` | more clients must get this share more done, or the lane gives |
| `--after` | `1` | steps to go on after the first lane gave |
| `--spool-rate` | `100` | events per second offered by each spool client |
| `--backend`, `--workers` | `postgres`, `4` | how `nova server` runs |
| `--workspaces` | off | upload as 2 to 64 workspaces, see [below](#workspaces) |
| `--no-drain` | off | write the spool without NATS and the forwarder |
| `--max-bytes` | 100 GiB | no further step once the disk use grew by this much |

## The lanes

All seven run at the same time with the same number of clients.

| Lane | Work |
|---|---|
| `capture` | runs captured through the SDK into the store `nova serve` reads, one lineage edge each |
| `otlp` | OTLP/JSON traces posted to `nova serve` |
| `spool` | events written to a spool directory per client, drained into NATS by a forwarder each |
| `lineage` | blast radius and edge pages on `nova serve` |
| `dashboard` | run list, a listed run's detail, statistics and search on `nova serve` |
| `upload` | capsule archives posted to `nova server` |
| `server-reads` | capsule list, a listed capsule's detail and lineage nodes on `nova server` |

In ten `otlp` or `upload` requests, six are new, one repeats an answered request, one is
malformed, one has a wrong token, and one closes the connection before the answer and is then
sent again. Only the new ones count for rates and times.

## What "gives" means

A lane gives at the first step where it had a wrong answer or an error, was turned away with 429
or 503, dropped spool events, or did not get `--min-gain` more done with more clients. The spool
lane has a fixed rate, so it gives when it writes less than 90% of what was offered.

The report names the first step and lane, and with it the CPU of the machine, of each server and
of the clients, and how long tasks waited for CPU, disk and memory. This is what was seen
together, not a proven cause. When the clients took most of the CPU, the machine gave, not the
server. The clients wait for each answer before the next request, so the times do not include
the wait of requests that a slower client could not send.

## What is checked

The exit code is 1, and the verdict `FAIL`, when one of these does not hold:

- every accepted run is stored once, under the id the client got, with the planned number of
  records and the digests its manifest names; an upload has the bytes that were sent;
- nothing that must be refused is accepted, and nothing refused is stored;
- a request whose outcome the client could not know is stored at most once;
- no listed run was missing, unfinished or short of records when a reader opened it;
- every accepted run is in its server's run list within `--index-wait` seconds, and every
  captured run has its one lineage edge;
- every spool event not counted as dropped is in the stream. The forwarder delivers at least
  once: a second copy of the same event is counted as a redelivery and is not a failure.

With Postgres, the report also counts the rows of every table that has any, so you can see what
the servers stored there.

## Workspaces

`--workspaces N` creates N workspaces in the one organization of `nova server`, each with a
`writer` API key, and switches on
[key binding](quotas-and-rate-limits.md#api-key-workspace-binding-enforcement-experimental-adr-0294).
The `upload` clients take turns in them, so use steps of N clients or more. Every step reports the
uploads and times of each workspace, which shows one that waits longer than the others.

An eighth lane, `isolation`, runs beside the load at 5 requests per second and client. With the
key of one workspace it asks for its own usage, and then for what is not its own: the usage and
the record of another workspace, the capsule list, a run of another workspace, and an upload in
another workspace's name. The run ends with verdict `FAIL` after the step in which one of these,
or a wrong token, was answered with a success. A refusal counts only when the server gives the
binding as its reason.

After the load, every workspace must be metered for exactly the uploads stored for it, and every
key is refused a stored run of each other workspace. Each of the six kinds of `isolation` request
must also have had its right answer at least once: when all of one kind ended in errors, 429 or
503, nothing was shown, and the verdict is `FAIL`. The report counts the outcomes of each kind
under `probes`.

This is not tenant isolation of the stored data. Capsules record no workspace, so a key without a
binding reads all of them, as the `server-reads` lane does. Metering works only while rate limits
are on, so the script switches them on with limits too high to be reached.

## What it does not cover

Crashes, power loss, a database outage, a full disk, credentials revoked during the load, tenants
on `nova serve`, Postgres row-level security, rate limits, sealing and evidence export, clients on other machines, and the browser. The report lists
them under `not_covered`. The time of a captured run is that of the whole run; for the overhead
added to one call, use `scripts/bench_capture_overhead_providers.py`.
