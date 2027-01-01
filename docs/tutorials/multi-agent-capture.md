# Capturing multi-agent systems

> **Who this is for:** engineers building systems where multiple AI agents
> communicate with each other — orchestrators calling sub-agents, pipelines
> of specialist agents, or fully autonomous agent meshes.

---

## The core question: same process or separate processes?

How NovaFabric captures a multi-agent system depends entirely on whether the
agents share one Python process or run as separate processes.

---

## Case 1: All agents in one process

LangGraph multi-agent graphs, AutoGen, CrewAI, and most agentic frameworks run all
agents inside a single Python process. One `nova capture` wraps the whole thing:

```bash
nova capture python orchestrator.py
```

Because NovaFabric hooks the HTTP clients (`requests`, `httpx`, `httpx2`, `aiohttp`,
`urllib3`) and the OpenAI and Anthropic SDKs at the process level, every
LLM call from every agent — orchestrator, analyst, writer, reviewer — goes through
the same hook. All of them land in one capsule, in chronological order:

```
model-calls.jsonl:
  09:00:01  system: "you are the coordinator..."   → "assign analysis to analyst"
  09:00:03  system: "you are the data analyst..."  → "here are the findings"
  09:00:05  system: "you are the report writer..."  → "here is the draft"
  09:00:07  system: "you are the coordinator..."   → "approved, publish"
```

You can tell which agent made which call by looking at the system prompt in each
event — each agent has a different one.

**What you get:** one capsule, the full back-and-forth conversation across all
agents, one `nova diff`, one `nova replay`. Zero code changes required.

---

## Case 2: Agents in separate processes

When Agent B is a service and Agent A calls it over HTTP:

```
[Agent A process]  →  HTTP call  →  [Agent B process]
  nova capture              ?              no capture
  wraps A                                 on B's side
```

`nova capture` on Agent A records everything on A's side — the outgoing HTTP call
and the response. But Agent B's internal LLM calls, tool calls, and reasoning steps
are invisible. You only see the boundary, not what happened inside B.

### Fix: wrap each process separately

```bash
# Terminal 1 — Agent B (the sub-agent / service)
nova capture --output-dir capsules/ python agent_b.py

# Terminal 2 — Agent A (the orchestrator)
nova capture --output-dir capsules/ python agent_a.py
```

Each gets its own capsule with its own full trace. You now have visibility inside
both agents.

**The remaining problem:** the two capsules are unlinked. You know what A did and
what B did, but the database doesn't know that A triggered B.

### Fix: `nova api-proxy` for shared LLM visibility

If both agents talk to the same LLM, route them both through the proxy:

```bash
# Start the proxy once
nova api-proxy --listen 127.0.0.1:9900 --upstream-url http://localhost:11434

# Agent B — points to proxy
OLLAMA_HOST=http://localhost:9900 nova capture python agent_b.py

# Agent A — also points to proxy
OLLAMA_HOST=http://localhost:9900 nova capture python agent_a.py
```

Both agents' LLM calls flow through the same proxy, which records them into **its
own** capsule (`--capsule-dir`, else a new capsule under a `$NOVAFABRIC_CAPSULE_DIR` you export,
else one under `./.novafabric/runs/<ulid>`). Each `nova capture` also writes its
own capsule for its process — so you get three directories in all. The proxy's holds only
the recorded calls: it has no `capsule.yaml`, so `nova validate` calls it an incomplete
capsule.

The proxy reads requests and replies in the OpenAI and Anthropic shapes. For a call to
Ollama's own API it records the model name and that the call happened, but not the reply
text or the token counts: `/api/chat` keeps the messages, `/api/generate` not even the
prompt. To have all of it, point the agent at Ollama's OpenAI-compatible `/v1` endpoint
through the proxy.

---

## Linking capsules: parent/child (primitive shipped — ADR-0039)

The missing piece for multi-process agents is **linking** — knowing that capsule B
was created because capsule A triggered it.

The parent/child primitive itself **is implemented** (ADR-0039): capsules carry
`parent_run_id` and `capsule_role`, and the env-var contract
(`capsule/env_contract.py`) reads `NOVAFABRIC_PARENT_RUN_ID`. It is wired today for
**distributed-job WORKER capsules** (the DRIVER/WORKER model of `cluster-scale.md`).
What is **not yet wired** is auto-population from the plain `nova capture` path: the
capture orchestrator passes `NOVAFABRIC_PARENT_RUN_ID` only to its opt-in spool event,
not into `capsule.yaml`, so the subprocess pattern below sets the linkage intent but
the emitted capsule does not yet record it.

The intended shape uses an environment variable:

```python
# Inside the orchestrator (Agent A), when spawning Agent B:
import subprocess, os

subprocess.run(
    ["nova", "capture", "--output-dir", "capsules/", "python", "agent_b.py"],
    env={
        **os.environ,
        "NOVAFABRIC_PARENT_RUN_ID": current_run_id   # links B to A
    }
)
```

Once this is wired, Agent B's capsule will record its parent run ID and the lineage graph
will show the full tree (**planned**; today neither happens for a plain `nova capture`):

```
orchestrator run (A)
    ├── analyst run (B)       triggered by A
    ├── writer run (C)        triggered by A
    └── reviewer run (D)      triggered by A
```

You will then be able to query: "show me everything that ran as part of orchestrator run A" —
across all processes, all machines, all timing.

The schema fields and env-var contract are shipped (ADR-0039); wiring them into the
plain `nova capture` orchestrator is the remaining step, pending empirical validation
on real multi-agent workloads.

---

## Case 3: MCP-based multi-agent

When the orchestrator calls sub-agents as MCP tools (served over stdio), use
`nova mcp-proxy` to capture the tool layer:

Configure the orchestrator to launch its MCP server **through the proxy** — i.e. set
the server command in the orchestrator's MCP client config to:

```bash
nova mcp-proxy -- python mcp_agent_server.py
```

Then capture the orchestrator:

```bash
nova capture python orchestrator.py
```

Because the orchestrator spawns the proxy, the proxy inherits the capture's
`NOVAFABRIC_CAPSULE_DIR`, so every tool call (agent-to-agent message) lands in
`tool-calls.jsonl` inside the orchestrator's capsule, alongside its own LLM calls.
(A stdio proxy started separately in another terminal cannot be reached by the
orchestrator, and would record into its own capsule.) MCP SDK `call_tool` calls are
also captured by the built-in MCP hook.

---

## Several captures in one process: scope and strict mode

*Status: **works today** for thread-scope propagation (a bug fix, on by default); strict mode
is **works today**, opt-in, default off (ADR-0224).*

The capture hooks are process-global: one set is installed, shared by every capture live in
the process, and removed when the last one ends. When captures overlap (for example two
framework-adapter runs on different asyncio tasks), each binds its own recorder and writer to
its task, so events raised there are filed in its own capsule. The first capture's marker says
`installed-contended` and the others say `scoped-concurrent`. Treat any marker other than
`installed` as a reason to check the capsule.

A call made where no capture's scope is bound is recorded only by a capture that covers the
whole process: under `nova capture` it goes to the run capsule. Any other such call, whether or
not exactly one capture is live, is written to no capsule, and each live capture counts it in
`capture-health.json` (`unattributed_events`, also included in `dropped_events`) and reads
`scoped-truncated`. A stream or generator run holds its capture's scope only while it is being
read. Nothing is added to a capsule after its capture has ended.

- **Threads follow their capture.** While the hooks are installed, `Thread.start`
  (including `Timer` and `Thread` subclasses) and `ThreadPoolExecutor.submit` (so `map` and
  `run_in_executor` too) carry the scope of the capture that handed the work off. A thread
  started inside a capture is that capture's for as long as the capture is live **and no other
  capture is live**. A pool item runs under its submitter's scope, not the scope of whichever
  capture created the worker; an item whose submitter was itself such a thread follows that
  thread. A thread that outlives its capture records nothing for it. Not covered: threads
  started before the capture bound its scope, threads started by native code, and pools other
  than `ThreadPoolExecutor`; their calls follow the rule above.
- **While captures overlap, a plain thread is nobody's.** A thread started inside run A that
  later serves run B's job cannot be told from A's own thread, so while another capture is live
  what such a thread records is **discarded**: it is written to neither capsule. Every live
  capture counts it under `discarded_ambiguous_events` in `capture-health.json` (per stream,
  counts only; also included in `unattributed_events` and `dropped_events`) and reads
  `scoped-truncated`. This applies to a plain thread a run starts for its own work too, and to
  an executor item submitted from such a thread. It does not apply to work that holds its
  capture's scope explicitly: a copied context, an executor item submitted from the capture's
  own code, `asyncio.to_thread`, a task. To keep a thread's records, hand it the context, taken
  where the work is handed over:

  ```python
  import contextvars

  jobs.put((contextvars.copy_context(), job))   # the sender
  context, job = jobs.get()                     # the worker
  context.run(job)
  ```

  Take a fresh copy for every job. A context copied once and reused files every job into the run
  it was copied in. A worker task that an `asyncio` run creates, or a worker that runs every
  job in one context copied inside a run, and that takes other runs' jobs from a queue, holds its
  creator's scope explicitly. It is **not** detected and files every job into its creator's run
  with nothing to mark it: do not share such a worker between runs.

  Two more cases are not detected either, because the check then sees only one capture and
  takes it for the case where a capture is alone:

  - Run B queues a job to a worker that was started inside run A, and B **ends before the job
    runs**. When the job runs, A is the only run left, so nothing says the job is B's: what it
    records is filed into A's capsule. A reads only `installed-contended`, with no count.
  - A whole-process capture (`nova capture`) and **one** run A. A worker started inside A that
    serves a job of the workload itself is filed into A, and the whole-process capsule lacks
    it, with nothing to say so.

  Both have the same remedy as above: do not share a worker that was started inside a run with
  other runs or with the workload's own jobs, and give each job its own copied context.
  Whenever a record **is** discarded because it came through an inherited scope while a second
  run was live, a whole-process capture is marked incomplete as well: the record may have been
  the process's own. Inside one Python process its wire marker then reads `scoped-truncated`
  (read it before the capture is released). Under `nova capture` what you see is the count in
  `dropped_events` of `capture-health.json`, filed under the `workload` source: the orchestrator
  does not read the wire marker, and `discarded_ambiguous_events` is not handed over.

  NovaFabric's own helper threads write no capture records, with one caveat: the alert-delivery
  thread (`events/sinks.py`) makes HTTP calls through `httpx` or `requests`. Started inside a run,
  those calls are recorded when that run is alone and discarded while another run is live.

  This is a change from earlier releases for plain threads: a thread that a run starts for its
  own work used to be recorded into that run also while another run overlapped, and is now
  discarded then. To keep its records, give the thread the run's context
  (`threading.Thread(target=contextvars.copy_context().run, args=(work,))`), run the work in an
  executor, use `asyncio.to_thread`, or do not run a second capture at the same time.
- **Where this is tested, and what the check costs.** The shared hooks are tested and supported
  on CPython 3.12 on Linux. Other Python versions, free-threaded builds, incremental or
  non-default garbage-collector settings and other Python implementations are **experimental**:
  they are not part of the test matrix, and nothing here is promised for them. The check that
  decides whether a record came through an inherited thread scope costs, measured on a loaded
  machine (read the numbers as relative): about 2 microseconds per write on a thread that holds
  its scope explicitly, about 10 microseconds on an inherited scope while no other capture is
  live, and 20 to 30 microseconds per discarded write, a fifth of a capsule write. Threads that
  all write through inherited scopes share one lock: with eight of them while two or three
  captures are live, the work took 35 to 60 microseconds per write across all threads, and the
  median single write took anywhere from 25 microseconds to 0.4 milliseconds depending on how the
  threads were scheduled. No wait reached the 5 second lock bound; the longest single call seen
  was under 0.1 seconds, on a loaded machine.
- **Strict mode refuses overlap instead of degrading.** If a contended capsule is worse for
  you than no capsule, set `NOVAFABRIC_CAPTURE_STRICT=1` (or pass `strict=True` to
  `novafabric.capture.hooks.install_all`). An overlapping capture then raises
  `ConcurrentCaptureRefused` before anything is installed, and the framework adapters remove
  the capsule directory they had just opened. Sequential captures are unaffected. This is the
  one deliberate exception to capture's fail-open rule, and only when you ask for it.

Output of a run against a temp directory (first capture A holds the hooks; B asks for strict):

```text
refused: ConcurrentCaptureRefused
non-strict second capture token kind: par:
```

```python
from novafabric.capture import hooks

owner = hooks.install_all(writer=writer_a, parent_span_id="a" * 16)
try:
    hooks.install_all(writer=writer_b, parent_span_id="b" * 16, strict=True)
except hooks.ConcurrentCaptureRefused:
    ...  # run B after A finishes, or drop strict
```

The default (no flag) is unchanged: B participates, with its own scoped capsule.
See also the [environment variable table](../cli-reference.md#environment-variables).

---

## What works today vs what's coming

| Topology | Capture today | What you get |
|---|---|---|
| Multiple agents, one process | `nova capture python orchestrator.py` | One capsule, full trace of all agents |
| Multiple agents, separate processes | `nova capture` on each separately | Separate capsules, unlinked |
| Shared LLM, separate processes | `nova api-proxy` + `nova capture` on each | Separate capsules, both fully traced, unlinked |
| MCP sub-agents | `nova mcp-proxy` + `nova capture` | Tool calls captured inside orchestrator capsule |
| Linked parent/child (cross-process) | ADR-0039 — primitive shipped; `nova capture` auto-linking not yet wired | Full provenance tree across processes |

---

## The honest limitation

The hard multi-agent problem — agents running on different machines, different
clusters, spawned dynamically at runtime — is where the plain `nova capture` path
still has a seam. You get per-agent capsules, and the parent/child primitive exists
(ADR-0039), but the `nova capture` orchestrator does not yet auto-stitch them into a
single provenance tree.

Wiring that stitching into `nova capture` is the remaining step (ADR-0039). The
`nova-testbench` was built to generate real multi-step, multi-agent workloads so the
parent/child path can be validated against actual traffic before it is enabled by
default. See `docs/tutorials/cluster-scale.md` for
the architecture at large scale.
