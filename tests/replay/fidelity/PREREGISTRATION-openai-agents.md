# S21 pre-registration: an OpenAI Agents SDK run with one function tool

Written 2026-12-18 on top of `836f67597`, before any code that runs S21 exists. The commit that
adds this file adds no test, server or workload change, so the order can be checked in the
history. Real `openai-agents` 0.26.2 over the real `openai` SDK.

## Support contract this rests on (read, not yet measured)

- `adapters/openai_agents.wrap_tools`: one `tool-calls.jsonl` record per function-tool call,
  with arguments and result kept at the `forensic` level; mocked replay returns the recorded
  result before the tool body runs, matched by the model's `call_id`.
- `capture/hooks/_openai.py` records each `responses.create` call: the text, the function calls
  with parsed arguments, the response id, input and output token counts.
- `replay/_dispatcher.py` (`_responses_payload`) rebuilds each `Response` from that record:
  item ids are derived from the response id and the `call_id`, the argument string is written
  again from the parsed object, and the token detail counts are zero.
- On the Responses API the request (`input`) is not compared with the recorded one.

## Scenario

Step `openai_agents` (model) with the claim-only step `openai_agents_tool` (tool), surface
`openai-agents Runner.run_sync with a function tool (Responses API, loopback server)`, level
`forensic`. A new harness-owned loopback server answers `/v1/responses`. The workload builds
an `Agent` whose model is `OpenAIResponsesModel` over an `AsyncOpenAI` client pointed at that
server, with one `@function_tool` `double(x)` returning `{"v": 2x}`, passed through
`wrap_tools` with class `read-only`, and calls `Runner.run_sync` once. SDK tracing is disabled.

Turn 1 (no tool output in `input`): a message `capture-answer:q1` and a function call
`double` `{"x":21}` (`call_id` `call_fid_1`). Turn 2: a message `capture-answer:q2`. Outside
the capture phase the server answers the canary, and asks for `x` = 99.

## Oracle

The server's own per-phase request and connection counters, and the sentinel file the tool
body appends to. Nothing is read from NovaFabric.

## Expected results

Verdict `faithful`: during capture the server receives 2 requests and the tool body runs once;
during replay the server receives no request and no connection and the body does not run. The
report says 2 model calls mocked, 1 tool call mocked, 0 live. The workload writes, in capture
and in replay alike:

- `final_output`: `capture-answer:q2`;
- `items`, in order: a message `capture-answer:q1`; a tool call `double`, `call_fid_1`,
  `{"x": 21}`; its output `{"v": 42}`; a message `capture-answer:q2`;
- `response_ids`: `resp_fid_1`, `resp_fid_2`;
- `usage`: 2 requests, 10 input, 14 output, 24 total tokens.

Three differences are expected **outside** the outcome. They are limitations of replay, not
part of the verdict, and go to a side log:

| value | capture | replay |
|---|---|---|
| item ids, in order | `msg_fid_1`, `fc_fid_1`, `msg_fid_2` | `msg_resp_fid_1`, `fc_call_fid_1`, `msg_resp_fid_2` |
| the function call's argument string | `{"x":21}` | `{"x": 21}` |
| cached and reasoning tokens of the run | 6 and 4 | 0 and 0 |

## Controls (the oracle must be able to fail; the report requires all three)

- The capsule without its second model-call record: `diverged`, and the server still receives
  no request.
- One request sent to the server around the SDK during replay, its answer written into the
  output: the server receives 1 request and the verdict is `live-reported` or
  `live-unreported`.
- A replay whose output is altered: `diverged`.

## Not covered

`Runner.run_streamed`, parallel tool calls, handoffs, `Agent.as_tool`, tools not passed
through `wrap_tools`, hosted and MCP tools, `OpenAIChatCompletionsModel`, the default client,
capture below the `forensic` level, `register()` capsules.
