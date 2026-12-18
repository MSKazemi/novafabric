# S18 pre-registration: AWS Bedrock `Converse`

Written 2026-12-18 on top of `a3dc31bcf`, before any code that runs S18 exists. The commit that
adds this file adds no test, server or workload change, so the order can be checked in the
history. Real `boto3` 1.44.23.

## Support contract this rests on (read, not yet measured)

- `capture/hooks/_bedrock.py`: the `urllib3` wire hook records `Converse`: the text and
  `toolUse` blocks, usage, stop reason, the rest of the response body verbatim, and an
  allowlist of response headers (`date`, `content-type`, `content-length`, `connection`,
  `x-amzn-requestid`, `x-amzn-errortype`).
- `replay/_bedrock_serve.py`: mocked replay rebuilds the body from the recorded one and the
  blocks, serves the recorded headers, and botocore parses both with its own parser.

## Scenario

Step `bedrock_converse`, surface `bedrock-runtime Converse (boto3)`, level `standard`. A
harness-owned HTTP server on the loopback interface answers `/model/<id>/converse`. boto3 is
pointed at it with `AWS_ENDPOINT_URL_BEDROCK_RUNTIME`, dummy credentials and region
`eu-central-1`; inherited `AWS_*` variables are removed. The workload makes two calls. The
reply to `q1` is text plus one `toolUse` block, the reply to `q2` is text only. Every reply
carries `metrics.latencyMs`, `usage.cacheReadInputTokens`, the headers `x-amzn-requestid` and
`x-fidelity-extra`.

## Oracle

The server's own per-phase request and connection counters. It answers
`capture-answer:<prompt>` in the capture phase and the canary in any other. Nothing is read
from NovaFabric.

## Expected results

Verdict `faithful`: the server receives 2 requests during capture and none, with no
connection, during replay; the capsule holds 2 model-call records; no live activity of any
kind. Capture and replay both write exactly this:

```json
{"bedrock_converse": [
  {"content": [{"text": "capture-answer:q1"},
               {"toolUse": {"toolUseId": "tooluse_fid_1", "name": "get_weather",
                            "input": {"city": "Paris", "days": 2}}}],
   "stop_reason": "tool_use", "request_id": "req-q1", "latency_ms": 41,
   "usage": {"inputTokens": 5, "outputTokens": 7, "totalTokens": 12,
             "cacheReadInputTokens": 3}},
  {"content": [{"text": "capture-answer:q2"}],
   "stop_reason": "end_turn", "request_id": "req-q2", "latency_ms": 41,
   "usage": {"inputTokens": 5, "outputTokens": 7, "totalTokens": 12,
             "cacheReadInputTokens": 3}}
]}
```

One difference is expected **outside** that output, and is measured separately: response
headers that are not on the allowlist are not served.

| per call | capture | replay |
|---|---|---|
| header names in `ResponseMetadata.HTTPHeaders` | `content-length`, `content-type`, `date`, `server`, `x-amzn-requestid`, `x-fidelity-extra` | `content-length`, `content-type`, `date`, `x-amzn-requestid` |

## Controls (the oracle must be able to fail; the report requires all three)

- The capsule without its second model-call record: `diverged`, and the server still receives
  no request.
- One request sent to the server around boto3 during replay: the server receives 1 request and
  the verdict is `live-reported` or `live-unreported`.
- A replay whose output is altered: `diverged`.

## Not covered

`ConverseStream`, `InvokeModel`, the async or LangChain clients, HTTP errors and retries, a
custom `endpoint_url` passed in code.

## Consequence for CI

The golden job's clean environment installs no `boto3`, and that job fails on a skipped test.
Adding S18 therefore adds `boto3` (version from `uv.lock`) to that environment.
