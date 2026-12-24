# Langfuse + NovaFabric, offline

**Use this when you want to** see what NovaFabric adds beside Langfuse, including what happens when
the receiver is down or a record is altered, without a Langfuse account or server.

**Status: experimental.** The receiver here is a **stand-in** ([`stand_ins.py`](stand_ins.py), on
loopback). It is not Langfuse and it accepts requests that Langfuse might refuse. All data is
made up; there is no real model, no key and no network call.

## Run it

You need Linux, Python 3.12 or later with `venv`, and a checkout of this repository. From
its top folder:

```bash
python3 -m venv ~/nova-langfuse-demo/venv
~/nova-langfuse-demo/venv/bin/pip install .
~/nova-langfuse-demo/venv/bin/python examples/langfuse-demo/run.py ~/nova-langfuse-demo/out
```

The installation downloads NovaFabric's own dependencies; the demo itself uses no network. It
prints `PASS` or `FAIL` per check, writes `~/nova-langfuse-demo/out/report.json`, and exits 1 on any
`FAIL`. To run it again, name another output directory.

Then look at the capsules yourself:

```bash
~/nova-langfuse-demo/venv/bin/nova verify ~/nova-langfuse-demo/out/capsules/fail/*/
~/nova-langfuse-demo/venv/bin/nova verify ~/nova-langfuse-demo/out/tampered   # exits 1: tool-calls.jsonl was modified
```

Everything is in `~/nova-langfuse-demo`; delete that folder when you are done.

## What each check shows

| Check | What happens |
|---|---|
| `capture` | [`agent.py`](agent.py) runs twice under `nova capture`: one run works, one has a failed model call and a failed tool call and exits 3. Both are sealed, with every call. |
| `local-checks` | `nova verify`, `nova validate` and `nova replay --mode forensic` pass for both. Nothing listens at the receiver's address until this and the next check are done. |
| `receiver-down` | An export is tried three times, and the receipt says `unreachable`. |
| `retry-after-down` | The receiver starts. The same run is sent again and arrives once, as the exporter described it. |
| `spans` | The request is one trace: the run, its calls below it, which of them failed, the model name and the token counts. |
| `lost-answer` | The receiver takes a request but its answer is lost. The same bytes are sent again, and the receipt says `possibly_duplicated`. |
| `wrong-key` | HTTP 401 is `rejected` and is not tried again. |
| `no-content` | No prompt, answer, tool argument, tool result or key is in any request, although the capsule holds that content. A made-up API token in it was redacted before it was stored. |
| `tampered` | In a copy, the failed tool call is changed to `success`. The export refuses the copy, nothing is sent, and `nova verify` exits 1. |
| `prompt-link` | A span shaped like the Langfuse SDK's ([`langfuse-sdk-spans.json`](langfuse-sdk-spans.json)) becomes a capsule that names the prompt and its version, says it was imported, and holds no message content. |
| `scores` | A score file shaped like the answer of Langfuse's API is imported twice and counted once, on the run and on a tool call, graded `imported_unverified`. The comments are not kept. |
| `wrong-scores` | A score of a trace you did not name, a score of the other run, and a known score with another value are not written. |
| `unchanged` | After all this both capsules are byte for byte the same and still verify. |

The API behind the steps is described in the [Langfuse guide](../../docs/integrations/langfuse.md).

## What this does not show

A pass here does not show:

- that a real Langfuse accepts, stores or shows these requests
- how Langfuse nests, times, prices or merges the spans
- that Langfuse's own SDK and its score export write what these made-up files hold
- Langfuse Cloud, access rights, speed, or a run with a real model

[The live check](../../integrations/langfuse/README.md) is what tests the first three, against a
self-hosted Langfuse in Docker: it reads the traces back through Langfuse's API, makes the prompt
link with Langfuse's own SDK and the scores in Langfuse itself.

Two limits hold with a real Langfuse too:

- **The seal is self-asserted.** `nova seal init` makes a local key, so a valid seal shows that the
  files did not change after sealing, not who made them.
- **What Langfuse holds is not evidence.** The capsule is. A trace can be changed or deleted there,
  and an imported score is a statement from a file, not proof that the evaluation ran.
