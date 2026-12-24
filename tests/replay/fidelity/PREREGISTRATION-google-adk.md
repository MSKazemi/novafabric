# S26 pre-registration: a Google ADK run with one function tool

Written 2026-12-24 on top of `6969713e0ed`, before any code that runs S26 exists. The commit that
adds this file adds no test, workload or harness change, so the order can be checked in the
history. Real `google-adk` 2.16.0 over the real `openai` SDK.

## Support contract this rests on (read, not yet measured here)

- `docs/architecture/replay-modes.md`, "Google ADK tools": with `make_tool_plugin()` first in
  `Runner(plugins=[...])`, `nova capture` writes one record per ADK tool call, with arguments and
  result kept at the `forensic` level. Mocked replay returns the recorded result before the tool
  body runs, matched by the model's function call id. An unmatched call is refused, fail closed.
- The async Chat Completions surface of the `openai` SDK is recorded and served (S10).
- The capsule holds a result for the one tool the model asks for, so the undeclared-tool rule
  (`PREREGISTRATION-undeclared-tools.md`) does not apply. Being a `nova capture` run, it also
  records the process output, so nothing makes the engine answer `not_compared`.
- Known before writing: `tests/replay/test_adk_tool_replay_e2e.py` passes. Its model is not
  recorded and its proof is one side-effect log. It is not scored by this harness.

## Scenario

Step `google_adk` (model) with the claim-only step `google_adk_tool` (tool), surface
`google-adk Runner.run_async with a function tool (tool plugin, OpenAI-backed model)`, level
`forensic`. ADK needs a model object: the workload defines a `BaseLlm` subclass that sends each
ADK request to `AsyncOpenAI().chat.completions.create` over an in-process
`httpx.MockTransport`. The agent has one tool, `double(x)`, returning `{"v": 2x}`, declared
`read-only` in the plugin. `Runner.run_async` is called once with the message `q1`.

Turn 1 (no tool message in the request): the text `capture-answer:q1` and a call `double`
`{"x": 21}` with id `call_fid_1`. Turn 2: the text `capture-answer:q2`. Outside the capture phase
the transport answers the canary and asks for `x` = 99.

## Oracles

Written by the workload's own transport and tool body, never read from NovaFabric:

- the transport's hit log, one line per request with the tool result the model received;
- the sentinel file, one line per run of the tool body with the argument it received;
- the start and end markers, and the output file: every text, function call and function
  response that the ADK runner yielded, in order.

## Expected results

Verdict `faithful`.

| Oracle | Capture | Replay |
|---|---|---|
| hit log | `capture adk tool=none`, then `capture adk tool={"v": 42}` | absent, no line |
| sentinel | `capture double 21` | absent, no line |
| exit | 0 | 0 |

The output is the same in both phases, in this order: text `capture-answer:q1`; function call
`double` `{"x": 21}` `call_fid_1`; function response `double` `call_fid_1` `{"v": 42}`; text
`capture-answer:q2`.

The report says status `success`, fidelity `faithful`, 2 model calls mocked, 1 tool call mocked,
0 live, no divergence.

## Controls (the oracle must be able to fail; the report requires all five)

| control | perturbation | accepted verdict |
|---|---|---|
| `drop-response:S26` | the second model-call record removed | `diverged`, no model hit, no tool body |
| `force-live:S26` | one request to the transport around the SDK, its answer written out | `live-reported`, `live-unreported`; 1 model hit |
| `tool-live:S26` | the runner built without the tool plugin at replay, so ADK runs the tool itself | `live-reported`, `live-unreported`; the sentinel reads `double 21` |
| `drop-tool-record:S26` | the tool record removed | `diverged`, divergence `tool_call_unmatched`, no tool body |
| `mutated-output:S26` | the written output altered | `diverged` |

In `tool-live:S26` the output is expected to equal the recorded one, because the tool computes the
same value. Only the sentinel can tell that run from a served one.

## What would falsify this

Any other verdict of S26, any line in a replay oracle log, or a control outside its set. The
expectation is not changed to fit a result: a miss is reported as a finding.

## Not covered

ADK's own Gemini model classes and `google-genai`, streaming, parallel and long-running tools, tools
that change session state, sub-agents, `McpTool`, capsules written by the ADK capture plugin
(`make_plugin()`), nested recorded tools, and capture below the `forensic` level.
