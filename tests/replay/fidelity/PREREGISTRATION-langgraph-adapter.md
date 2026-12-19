# S25 pre-registration: a LangGraph run captured by the native adapter

Written 2026-12-19 on top of `c246144fd`, before any code that runs S25 exists. The commit that
adds this file adds no test, workload or harness change, so the order can be checked in the
history. Real LangGraph and `langchain-core` over the real `openai` SDK.

## Support contract this rests on (read, not yet measured here)

- `adapters/langgraph.wrap`: the adapter writes the capsule itself, with no `nova capture`, and
  records the process invocation. Mocked replay re-runs the entry script (ADR-0306 Q7).
- An unwrapped `@tool` run by `ToolNode` is recorded as observed, with its result at the
  `forensic` level, and served in a strict replay.
- `docs/architecture/replay-modes.md`: such a capsule records neither the process output nor
  file effects, so its fidelity verdict is never `faithful` (`not_compared` when nothing
  differs).

## Scenario

Steps `langgraph_adapter` (model) and the claim-only `langgraph_tool` (tool), surface
`LangGraph wrap() adapter capsule, StateGraph with an unwrapped @tool`, level `forensic`. The
harness runs `python agent.py` (a copy of `_adapter_workload.py`) in the scenario's work
directory. The graph is agent -> `ToolNode` -> agent; the model is the `openai` SDK over an
in-process `httpx.MockTransport`; the tool is `double(x)` returning `{"v": 2x}`.

Turn 1: content `capture-answer:q1` and a call `double` `{"x": 21}` (`call_fid_1`). Turn 2:
content `capture-answer:q2`. Outside the capture phase the transport answers the canary and
asks for `x` = 99.

## Oracle

The transport's own hit log, the sentinel file the tool body appends to, the workload's start
and end markers, and its output file. Nothing is read from NovaFabric.

## A harness verdict that is added

`not-compared`: the oracles see what `faithful` requires (executed, no live activity, outcome
equal, in budget, every claimed surface exercised) and the engine's own report says
`not_compared`. It is not `faithful`, is counted apart in the report, and the report can only
move a run down to it, never up.

## Expected results

Verdict `not-compared`. Capture: 2 model hits, 1 tool body. Replay: 0 model hits, 0 tool
bodies, exit 0. The report says status `success`, 2 model calls mocked, 1 tool call mocked,
0 live, fidelity `not_compared` with the check `stdout_sha256` not compared. The workload
writes, in capture and in replay alike, the four messages in order: the human `q1`; the reply
`capture-answer:q1` with the call `double` `{"x": 21}` `call_fid_1`; the tool message
`{"v": 42}` for `call_fid_1`; the reply `capture-answer:q2`.

## Controls (the oracle must be able to fail; the report requires all seven)

| control | perturbation | accepted verdict |
|---|---|---|
| `drop-response:S25` | the second model-call record removed | `diverged`, no model hit |
| `force-live:S25` | one request to the transport around the SDK, its answer written out | `live-reported`, `live-unreported` |
| `tool-live:S25` | the tool's function called around the graph | `live-reported`, `live-unreported` |
| `mutated-output:S25` | the written output altered | `diverged` |
| `facet-removed:S25` | `facets.process_invocation` removed from the capsule | `refused`, nothing ran |
| `entry-changed:S25` | `agent.py` edited after capture | `refused`, guard `entry_changed` |
| `second-run:S25` | the replayed process runs the graph twice | `diverged`, divergence `adapter_run_count_mismatch`, no live call |

## Not covered

Tools passed through `wrap_tools` (tested in `tests/replay/test_langgraph_adapter_replay_e2e.py`,
not scored here), async and streamed graphs, subgraphs, checkpointers, `Command` results,
other adapters, ADK, and capture below the `forensic` level. No claim about file effects.
