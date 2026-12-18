# S19 pre-registration: AWS Bedrock `ConverseStream`

Written 2026-12-18 on top of `2d8eedc25`, before any code that runs S19 exists. The commit that
adds this file adds no test, server or workload change, so the order can be checked in the
history. Real `boto3` 1.44.23.

## Support contract this rests on (read, not yet measured)

- `capture/hooks/_bedrock.py` (`StreamFolder`): every stream event is kept in order. A text or
  tool-input delta is kept as its length, the text itself in the canonical message and the raw
  tool input in the block map. Past `MAX_EVENT_MAP` events the map is dropped.
- `replay/_bedrock_serve.py` (`_stream_body`): mocked replay re-encodes the recorded events,
  cutting each delta to its recorded length, and botocore decodes them with its own parser.

So, unlike the OpenAI streams of S17, chunk boundaries and the bytes of the tool input should
survive.

## Scenario

Step `bedrock_converse_stream`, surface `bedrock-runtime ConverseStream (boto3)`, level
`standard`. The loopback server of S18 also answers `/model/<id>/converse-stream` with an
`application/vnd.amazon.eventstream` body from a harness-owned encoder. The workload makes two
calls. To `q1`: `messageStart`, three text deltas, `contentBlockStop`, a `toolUse`
`contentBlockStart`, the input JSON `{"city":"Paris","days":2}` in two deltas,
`contentBlockStop`, `messageStop` (`tool_use`), `metadata`. To `q2`: `messageStart`, three text
deltas, `contentBlockStop`, `messageStop` (`end_turn`), `metadata`.

## Oracle

The server's own per-phase request and connection counters. It answers
`capture-answer:<prompt>` in the capture phase and the canary in any other. Nothing is read
from NovaFabric.

## Expected results

Verdict `faithful`: the server receives 2 requests during capture and none, with no
connection, during replay; the capsule holds 2 model-call records; no live activity of any
kind. The workload writes every event as botocore yields it, and capture and replay both write
exactly this (`T` = the text deltas `capture-`, `answer:`, `<prompt>`, each as
`{"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": ...}}}`; `M` =
`{"metadata": {"usage": {"inputTokens": 5, "outputTokens": 7, "totalTokens": 12},
"metrics": {"latencyMs": 41}}}`):

| `q1` | `q2` |
|---|---|
| `messageStart` (`assistant`) | `messageStart` (`assistant`) |
| `T` (three events) | `T` (three events) |
| `contentBlockStop` 0 | `contentBlockStop` 0 |
| `contentBlockStart` 1, `toolUse` `tooluse_fid_1` `get_weather` | `messageStop` `end_turn` |
| delta 1, `toolUse.input` `{"city":"Paris",` | `M` |
| delta 1, `toolUse.input` `"days":2}` | |
| `contentBlockStop` 1 | |
| `messageStop` `tool_use` | |
| `M` | |

No difference is expected inside or outside this output, apart from the response headers
already recorded for S18.

## Controls (the oracle must be able to fail; the report requires all three)

- The capsule without its second model-call record: `diverged`, and the server still receives
  no request.
- One request sent to the server around boto3 during replay: the server receives 1 request and
  the verdict is `live-reported` or `live-unreported`.
- A replay whose output is altered: `diverged`.

## Not covered

A stream that raises part-way or is abandoned, in-stream exception frames, more events than the
event map keeps, `InvokeModelWithResponseStream`, async clients.
