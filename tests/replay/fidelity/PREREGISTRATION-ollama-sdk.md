# S20 pre-registration: the Ollama Python SDK

Written 2026-12-18 on top of `5677e8324`, before any code that runs S20 exists. The commit that
adds this file adds no test, server or workload change, so the order can be checked in the
history. Real `ollama` 0.6.5. S7 covers `/api/chat` through a plain `httpx.post`; this is the
SDK client, its streaming path and its response types.

## Support contract this rests on (read, not yet measured)

- `capture/hooks/_ollama.py`: a response is folded into one record: the joined text and
  thinking, the tool calls, the scalar fields of the final (`done`) object, and for a stream
  the size of every chunk.
- `replay/_ollama_serve.py` (`ollama_response_objects`): mocked replay rebuilds the objects
  from that record. A stream is cut back into the recorded chunk sizes. Every rebuilt chunk
  carries the `created_at` of the **final** object, so the per-chunk timestamps of a real
  Ollama stream are not reproduced.

## Scenario

Step `ollama_sdk`, surface `ollama.Client.chat (SDK, loopback server)`, level `standard`. A
second harness-owned loopback server, named by `OLLAMA_HOST`, answers `/api/chat`; the
workload builds `ollama.Client()` with no argument. Two calls, model `fidelity-sdk-model`. To
`q1`, `stream=False`, with one tool declared: one JSON object with text, thinking and one tool
call `get_weather` `{"city":"Paris","days":2}`. To `q2`, `stream=True`: NDJSON with three text
chunks and a `done` chunk, each with its own `created_at`.

## Oracle

The server's own per-phase request and connection counters. It answers
`capture-answer:<prompt>` in the capture phase and the canary in any other. Nothing is read
from NovaFabric.

## Expected results

Verdict `faithful`: the server receives 2 requests during capture and none, with no
connection, during replay; the capsule holds 2 model-call records; no live activity of any
kind. The workload writes what the SDK returns (`model_dump(exclude_none=True)`), and capture
and replay both write exactly this. `F` = `"done_reason": "stop", "total_duration": 5000000,
"load_duration": 1000, "prompt_eval_count": 5, "prompt_eval_duration": 2000, "eval_count": 7,
"eval_duration": 3000`.

- `q1`: `model`, `created_at` `2026-01-01T00:00:00Z`, `done: true`, `F`, and `message`:
  `role` `assistant`, `content` `capture-answer:q1`, `thinking` `considering q1`,
  `tool_calls` `[{"function": {"name": "get_weather", "arguments": {"city": "Paris",
  "days": 2}}}]`.
- `q2`: four chunks, `created_at` removed: `{model, done: false, message: {role: assistant,
  content}}` with content `capture-`, `answer:`, `q2`; then `{model, done: true, F, message:
  {role: assistant, content: ""}}`.

One difference is expected **outside** the outcome and is a limitation of replay, not part of
the verdict: the `created_at` of the four streamed chunks goes to a side log. At capture it is
`2026-01-01T00:00:01Z` to `...:04Z`; at replay all four are expected to be `...:04Z`.

## Controls (the oracle must be able to fail; the report requires all three)

- The capsule without its second model-call record: `diverged`, and the server still receives
  no request.
- The `q1` request sent to the server around the SDK during replay: the server receives 1
  request and the verdict is `live-reported` or `live-unreported`.
- A replay whose output is altered: `diverged`.

## Not covered

`AsyncClient`, `generate()`, `embed()`, function objects passed as tools, the turn that returns
a tool result to the model, a stream that fails part-way or is abandoned, the default host.
