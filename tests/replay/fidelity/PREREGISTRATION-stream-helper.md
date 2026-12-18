# S17 pre-registration: the OpenAI `chat.completions.stream()` helper

Written 2026-12-18 against `8735bd711`, before any code that runs S17 exists. The commit that
adds this file adds no test, server or workload change, so the order can be checked in the
history. Real `openai` SDK.

## Support contract this rests on (read, not yet measured)

- `replay/_support_matrix.py`: the helper is captured through `create(stream=True)` and
  replayed by running the SDK's own stream accumulator on the replayed chunks.
- `replay/_dispatcher.py` (`_openai_chat_chunks`): per choice, one delta with the role and
  the full content, one delta per tool call with the full arguments, then the finish reason.
  The provider's chunk boundaries are not recorded.
- `capture/hooks/_tool_call_refs.py`, `_dispatcher._arguments_json`: tool-call arguments are
  stored parsed and served back through `json.dumps`.

## Scenario

Step `stream_helper`, surface `openai.chat.completions.stream() helper (sync)`, level
`standard`. A harness-owned HTTP server on the loopback interface answers
`/v1/chat/completions` with server-sent events. The workload makes two calls through the
helper. The reply to `q1` is text plus one function tool call, the reply to `q2` is text
only. The server splits the text into three deltas and the argument string into two, and
sends the arguments as compact JSON, `{"city":"Paris","days":2}`.

## Oracle

The server's own per-phase request and connection counters. It answers
`capture-answer:<prompt>` in the capture phase and the canary in any other. Nothing is read
from NovaFabric.

## Expected results

Verdict `faithful`: the server receives 2 requests during capture and none, with no
connection, during replay; the capsule holds 2 model-call records; no live activity of any
kind. Capture and replay both write exactly this:

```json
{"stream_helper": [
  {"deltas": "capture-answer:q1", "content": "capture-answer:q1",
   "finish_reason": "tool_calls",
   "tool_calls": [{"id": "call_fid_1", "name": "get_weather",
                   "arguments": {"city": "Paris", "days": 2}}]},
  {"deltas": "capture-answer:q2", "content": "capture-answer:q2",
   "finish_reason": "stop", "tool_calls": []}
]}
```

The output holds what a consumer folds the stream into, with arguments parsed. Two
differences are expected **outside** that output, and are measured separately so that the
verdict does not hide them:

| per call | capture | replay |
|---|---|---|
| `content.delta` events | 3 | 1 |
| `q1` argument string | `{"city":"Paris","days":2}` | `{"city": "Paris", "days": 2}` |

## Controls (the oracle must be able to fail)

- The capsule without its second model-call record: verdict is not `faithful`, and the
  server still receives no request.
- One call forced past the SDK to the server during replay: the server receives 1 request
  and the verdict is `live-reported` or `live-unreported`.

## Not covered

Async helper, `response_format` parsing, several choices, a stream that fails part-way,
usage chunks, the Responses API helper.
