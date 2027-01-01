# Warm capture daemon

> **Status: experimental.** Linux only. Opt-in — with no daemon running,
> `nova capture` behaves exactly as it always has. Introduced by
> [ADR-0092](./decisions.md); extends
> [ADR-0020](./decisions.md);
> realizes the "resident emitter" idea (SI-2).

This is a focused guide to one of NovaFabric's more intricate pieces. Read it if
you run many captures on one node (a fleet, an HPC job array, a CI farm) and want
to remove the per-run startup cost — or if you're extending the daemon.

---

## 1. The problem in one paragraph

`nova capture <cmd>` is a fresh Python process per run. Before it can do anything
it pays a **cold-start**: the Python interpreter plus importing the `novafabric`
package. On a warm filesystem that is a few hundred milliseconds; on a cold
filesystem / first-run-per-node it was measured at **~3 seconds** (SPK-COL-2).
The steady-state per-event capture cost is already tiny (+0.36 %), so the thing
worth removing at fleet scale is **process startup paid once per run**.

This is exactly how every mature edge-telemetry agent is built — the
OpenTelemetry **agent** pattern (one collector per node), the Datadog Agent,
Vector, Fluent Bit — a long-lived node-resident process, never a fresh process
per workload.

## 2. The idea: pay the import once, fork per run

```
┌──────────────────────────────────────────────────────────────────────────┐
│  nova daemon start   (one warm process per node)                           │
│  • imports novafabric ONCE  ── pays the cold-start a single time           │
│  • listens on  $NOVAFABRIC_HOME/run/capture.sock  (AF_UNIX, 0600)          │
└───────────────┬────────────────────────────────────────────────────────────┘
                │  per run:
   novacap  ───►│  1. send {argv, cwd, env}
 (thin client)  │  2. parent os.fork()  ──►  worker (copy-on-write WARM, ~0 import)
                │◄─────────────────────────── ready
                │  3. pass stdin/stdout/stderr (SCM_RIGHTS)
                │  4. start ─────────────────► (nothing runs before this)
                │                              • take your stdio and umask
                │                              • run nova capture --no-daemon
                │                              • write capsule + seal + lineage
                │◄─────────────────────────── exit code
   exit(code) ◄─┘
```

Each run is served by a **fork** of the already-warm parent. The fork inherits
all imported modules via copy-on-write, so the worker pays essentially **zero**
import cost — and it is a full separate process, so it keeps NovaFabric's
invariant **"one run = one process, one capsule = one writer."** The worker runs
`nova capture --no-daemon` itself, with your working directory, environment, umask
and signal settings. The capsule, its file permissions, the printed result and
warnings, and the exit status are therefore those of a plain `nova capture`
(covered by automated fidelity tests).

One difference: the worker does not run [operator maskers](cli-reference.md#nova-capture-cmd),
so `novacap` ignores `.novafabric/masking.yaml`. Start a run that needs them with
`nova capture`, which does not hand a run with maskers configured to the daemon.

> **Why fork and not threads?** Threads would share one process, breaking the
> one-writer invariant and forcing a risky rewrite of the capture core's
> module-global state. A forked run is also isolated: if it crashes or runs out
> of memory, only that run dies — not the daemon and every other run.

## 3. Using it

### Start the daemon

```bash
nova daemon start                 # foreground (recommended under a supervisor)
nova daemon start --max-concurrency 128
nova daemon status                # "running" / "not running"
nova daemon stop                  # graceful SIGTERM
```

Run `nova daemon start` under a process supervisor — systemd, a Slurm Prolog, or
a Kubernetes DaemonSet — so it stays alive for the node's lifetime.

### Capture through it

Use the thin client **`novacap`** as your per-run entry point:

```bash
novacap python agent.py
```

`novacap` imports **no** NovaFabric code, so it starts in tens of milliseconds.
It forwards your command, working directory, and environment to the daemon and
passes your terminal through, so the workload behaves exactly as if you'd run it
directly. **If no daemon is reachable, `novacap` falls back to
`nova capture --no-daemon` automatically — it never blocks your workload.**

For fleet use, make `novacap` the per-run wrapper (e.g. inside your Slurm
`srun` line). That is where the cold-start saving is actually realized.

### Or let `nova capture` delegate

`nova capture` gained `--daemon/--no-daemon` (default **auto**):

```bash
nova capture python agent.py          # delegates to the daemon if one is running
nova capture --no-daemon python agent.py   # always in-process
```

A **plain** capture delegates; a capture that passes **any** option beyond the
command (`--runner`, `--timeout`, `--asset`, `--require-asset-status`,
`--environment`, `--experiment`/`--variant*`, `--session*`, `--fast-emit`,
`--emit-spool`, `--emit-otel-genai`, `--capture-media`, `--pipeline`,
`--mark-provenance`, `--output-dir`, …) runs **in-process** so those flags are honored (the thin client only forwards
argv/cwd/env). Note that invoking `nova capture` already pays its own import, so
the full cold-start win comes from invoking `novacap` directly.

How `nova capture` decides where a run executes (`--no-daemon` always takes the
in-process branch):

```mermaid
flowchart TD
    C["nova capture CMD"] --> P{"plain invocation?<br/>(no options)"}
    P -- no --> IP["capture in-process"]
    P -- yes --> R{"daemon socket<br/>reachable?"}
    R -- no --> IP
    R -- yes --> N["exec novacap → daemon"]
    N --> B{"worker answers ready<br/>within 10 s?"}
    B -- yes --> W["novacap sends start;<br/>warm worker captures the run"]
    B -- "no, refused or silent" --> IP
```

## 4. What it does — and does not — speed up (honest boundary)

There are **two** startup costs in a capture:

| # | Cost | Removed by the daemon? |
|---|------|------------------------|
| **#1** | the **orchestrator** process importing `novafabric` | ✅ yes — paid once at `daemon start` |
| **#2** | the **workload** process importing `novafabric` via `sitecustomize` to install the in-process wire hooks (only for nova-instrumented **Python** agents) | ❌ no — runs in the agent's own process |

Measured on a developer laptop (warm filesystem) in June 2026 and not repeated since:

| workload | direct `nova capture` | `novacap` (warm daemon) | reduction |
|---|---|---|---|
| `/bin/true` (no workload-side nova import) | 593.9 ms | 209.6 ms | **−64.7 %** |
| `python -c pass` (nova-instrumented agent) | ~1.62 s | ~1.43 s | ~−9–12 % |

So the daemon delivers a large win on the orchestrator cold-start (#1) — and the
remaining cost for a Python agent is its own hook-install import (#2).
On cold-filesystem / first-run-per-node fleets, #1 is seconds, so the absolute
saving there is much larger than the warm-fs laptop numbers above.

**`--fast-emit` attacks cost #2 (shipped, v0.54.0).** The default hook installer
imports *every* present SDK (`openai`, `mcp`, `requests`, …) at the workload's
startup purely to patch it — ~717 ms for `openai`, ~340 ms for `mcp`, paid even
when the workload never calls them. `nova capture --fast-emit python agent.py`
patches each SDK only if/when the workload itself imports it, so unused SDKs are
never imported by capture:

| workload | eager (default) | `--fast-emit` | reduction |
|---|---|---|---|
| pure compute (imports no instrumented SDK) | ~2068 ms | ~464 ms | **−78 %** |
| `import openai` (one SDK, used) | ~2223 ms | ~1509 ms | **−32 %** |

The saving scales inversely with how many SDKs the workload uses. It is meant to
record the same calls; an SDK it could not patch, or patched late, is counted as a
lost record in `capture-health.json`. `--fast-emit` and the daemon cannot currently be combined: `--fast-emit`
forces an in-process run, and the daemon worker does not enable fast-emit. See [§3](#3-using-it) below for usage.

## 5. Safety and security

- **Permissions.** A run uses your umask, so its files are no more open than without
  the daemon. If your group or supplementary groups differ from the daemon's (after
  `newgrp` or `sg`, or because you joined a group after the daemon started), the
  daemon refuses the run (`different-groups`) and it goes direct.
- **Maskers.** The daemon runs no [custom maskers](developer-guide.md#writing-a-custom-pii-masker-adr-0135--experimental).
  In a directory with `.novafabric/masking.yaml`, `novacap` does not contact the daemon
  and runs `nova capture --no-daemon` instead, so such a run pays the cold start. A worker
  also refuses such a run (`project-masking-config`), and one whose working directory it
  cannot enter (`working-directory-unavailable`), before the workload starts.
- **Never blocks the workload.** Socket missing or unreachable, or no answer within
  10 seconds (a stopped or hung daemon) → the client falls back to a direct
  `nova capture --no-daemon` run. A run started with stdin, stdout or stderr closed
  (`>&-`) goes direct too, without contacting the daemon. If the daemon **refuses** the
  run — at the concurrency cap (`busy`), an unknown request (`bad-op`), or a
  socket owned by another user (`uid-denied`) — `novacap` prints a one-line
  `novacap: capture daemon refused the run (<reason>) …` warning on stderr and
  runs the workload directly the same way. Likewise, `nova capture` with a reachable
  daemon but no runnable `novacap` on `PATH` warns and captures in-process. A daemon
  crash does not kill in-flight runs (they are independent processes); only *new*
  runs fall back.
- **Never runs the workload twice.** A run starts in two steps: the worker answers
  `ready` and runs nothing until `novacap` sends `start`. Every fallback happens
  before `start`, and a daemon that wakes up later finds the connection closed.
  `novacap` passes your stdin/stdout/stderr only after `ready`, so a daemon that
  does not answer holds none of your pipes: `novacap … | next-command` and
  `$(novacap …)` end when the direct run ends.
- **Old and new versions do not mix.** After an upgrade, a daemon that is still
  running the previous version refuses the new client's request (`bad-op`) and the
  run goes direct. Restart the daemon to get the warm start back.
  **Before a downgrade to a release older than v0.107.0, stop the daemon**
  (`nova daemon stop`): those clients take the newer daemon's `bad-op` answer as the
  result and exit `1` without running the workload.
- **No silent re-runs.** If the daemon or its worker disappears *after* `start`, `novacap` exits 1 with a `lost the capture daemon mid-run` warning and
  does **not** re-run the workload — it may already have had side effects.
  Re-run it yourself if that is safe.
- **Cancellation, no orphans.** Each run is its own process group. Ctrl-C on
  `novacap` (or the client disconnecting) terminates the run's whole process group
  (SIGTERM, then SIGKILL after a short grace).
- **Your signal settings, not the daemon's.** A run ignores SIGHUP, SIGINT, SIGQUIT
  or SIGTERM only if `novacap` itself does, as with `nova capture`. A daemon started
  in the background (which ignores SIGINT) does not pass that on.
- **Local only.** The socket is an `AF_UNIX` socket under
  `$NOVAFABRIC_HOME/run/` (directory `0700`, socket `0600`, owned by the agent
  UID). Connections from other UIDs are rejected (`SO_PEERCRED`). The check runs
  both ways: before it sends anything (the request carries your environment and
  your terminal's stdin/stdout/stderr), `novacap` reads the UID of the process
  serving the socket and, if it is not yours or cannot be read, sends nothing,
  prints a `novacap: … served by uid N, not by you …` warning and runs the
  workload directly. **There is no network listener.** No root is required.
- **Malformed input drops only that connection.** A request frame larger than
  16 MiB, or one that is not a UTF-8 JSON object (for example an HTTP request
  sent to the socket), is refused before it is buffered: the daemon closes that
  client and keeps serving. A bad frame on a running worker's control connection
  cancels that run, the same as a client disconnect.
- **No new dependencies.** Pure Python standard library.

## 6. Configuration

| Setting | How | Default |
|---|---|---|
| Socket path | `NOVAFABRIC_CAPTURE_SOCKET` | `$NOVAFABRIC_HOME/run/capture.sock` |
| Data root | `NOVAFABRIC_HOME` | `~/.novafabric` |
| Max concurrent runs | `nova daemon start --max-concurrency N` | 64 |

The directory that holds the socket must be yours with no group or other access.
`nova daemon start` creates a missing one with mode `0700`; it never changes the
mode of an existing one, and it replaces an existing file at the socket path only
if that file is a socket you own. Otherwise it prints why and exits `1`. With a
`NOVAFABRIC_CAPTURE_SOCKET` override, use a directory made for the socket, not
your home directory or `/tmp`.

A running daemon holds a lock on `<socket>.lock` beside the socket, so a second
`nova daemon start` exits `1` instead of taking the socket over. The lock goes with
the process; the file stays and needs no cleanup. On a filesystem without file
locks the daemon starts without this guard. A unix socket path can be 107 bytes at
most: with a longer `NOVAFABRIC_HOME`, set `NOVAFABRIC_CAPTURE_SOCKET` to a shorter
path.

## 7. Troubleshooting

- **`novacap` is no faster than `nova capture`.** Your workload is a
  nova-instrumented Python process, so cost #2 dominates — that's expected (see
  §4). Try a non-Python workload to see the #1 saving, or add `--fast-emit`
  (v0.54.0) to cut the unused-SDK part of #2.
- **`nova daemon status` says "not answering".** A process holds the socket but did
  not reply within 10 seconds (stopped, hung or badly overloaded). Runs go direct
  meanwhile. Resume or kill that process, then start the daemon again.
- **`nova daemon status` says "not running" but a socket file exists.** A stale
  socket from a crashed daemon. `nova daemon stop` removes a stale pidfile;
  delete the socket file if needed and `nova daemon start` again.
- **Permission denied connecting / `refused the run (uid-denied)`.** The socket
  is owned by the UID that started the daemon; run `novacap` as the same user, or
  point `NOVAFABRIC_CAPTURE_SOCKET` at your own daemon. The run itself still
  happens (directly, without the warm-start saving).
- **`novacap: the capture daemon socket … is served by uid N, not by you`.** The
  socket at that path belongs to another user's daemon, so `novacap` sent it
  nothing and ran the workload directly. Point `NOVAFABRIC_CAPTURE_SOCKET` (or
  `NOVAFABRIC_HOME`) at a path only you can write and start your own daemon there.
- **`refused the run (different-groups)`.** The daemon runs with other groups than
  your shell. Restart it from a session with the same groups.
- **`refused the run (busy)`.** The daemon is at `--max-concurrency`; the run
  went direct. Raise the cap if this is routine.

## 8. Roadmap (what comes next)

This is **slice A** of the resident-emitter work. Status:

- **Slice B — shipped (v0.54.0):** `nova capture --fast-emit` defers hook install
  so unused SDKs are never imported at startup (attacks cost #2). See [§4](#4-what-it-does--and-does-not--speed-up-honest-boundary).
- **Slice C — C0 experimental:** `nova capture --emit-spool` writes run-boundary
  EventEnvelope v1 records to a local spool (`$NOVAFABRIC_SPOOL_DIR`), and the
  resident Go binary `novafabric-spool-forwarder` drains it and publishes to a NATS
  JetStream stream on `<prefix>.<run_id>` (flags and exit codes:
  [collector reference](collector-reference.md#novafabric-spool-forwarder)). Signing is
  designed to happen at the **hub**, not the edge — compute nodes hold no NovaSeal keystore
  (hub-sign default; preserves the HPC air-gap) — so the published envelopes are unsigned
  until the hub exists. Delivery is at least once: an event leaves the spool only when the
  destination stream has acknowledged it. A segment whose content the forwarder cannot take
  is renamed to `*.unreadable` and **not** sent; it is kept for an operator.
  Remaining: hub-sign + offline verify (C1), the OTel-Arrow gateway hop (C2,
  `deploy/collector-arrow/`), and Slurm/K8s rollout (C3).
- **Deployment artifacts** — a Kubernetes DaemonSet manifest and a Slurm
  Prolog/Epilog rollout.

See [ADR-0092](./decisions.md) for the full design and
rationale, and the
[cluster-scale architecture](./architecture.md) for where
the edge emitter sits in the larger picture.
