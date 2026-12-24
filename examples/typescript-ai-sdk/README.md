# TypeScript agent: Vercel AI SDK (experimental)

**Use this when you want to** see an agent that is not written in Python end up in a Run Capsule,
and check that evidence offline.

[`agent.mts`](agent.mts) is a small agent on the [Vercel AI SDK](https://ai-sdk.dev) (Apache-2.0).
Its model is a scripted server inside the same process: no key, provider account or real data. It
sends its OpenTelemetry spans to `nova serve`, which writes one capsule per run. This is an
**import of what the agent's telemetry reported**, not native capture.

```bash
python examples/typescript-ai-sdk/run.py /tmp/typescript-ai-sdk
```

You need Node 22.6 or later with npm, and `novafabric[serve]` in that Python. The output directory
must not exist. `npm ci` downloads the locked packages into a temporary directory; nothing after it
leaves loopback. The exit code is 0 only when every step below passed. It is 77 when Node or npm is
missing.

## What it checks

1. `npm ci` accepts the lockfile (exact versions, integrity hashes, no install scripts).
2. With telemetry off, the agent does its work and no capsule appears.
3. With telemetry on, three runs give three capsules: a tool call that works (`success`), a tool that
   throws (`partial`) and a stream that breaks off (`partial`). The number of calls is compared with
   the agent's own count, not with its telemetry.
4. No prompt, answer, tool argument, result or error text is in a capsule, and the capsule lists what
   was withheld.
5. With sockets disabled, `nova verify` accepts each sealed capsule and an Evidence Bundle, and
   rejects an altered copy of each.
6. `nova evidence completeness --coverage` states what this path does not capture.

`report.json` in the output directory has the steps passed, the size of each capsule, and the wall
time and peak memory of the agent with telemetry off and on. That is one run of each, not a
benchmark. The agent's JavaScript heap is capped at 256 MiB and each step at 5 minutes.

The signing keys are made for this run and deleted with it. A pass shows that the files are
unchanged since they were sealed, not who made them or that the telemetry was complete.

## What is not captured

See [what this path does not capture](../../docs/integrations/typescript-ai-sdk.md#compared-with-python-capture).

## Versions

`package.json` pins exact versions. `@opentelemetry/api` stays at 1.9.1 because `@ai-sdk/otel`
depends on that version, and the OTLP exporter at 0.223.3 because 0.301 and later need `api` 1.10. The
types in `agent.mts` are removed by Node, not checked.
