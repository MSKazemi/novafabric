# S17 amendment pre-registration: a replayed stream keeps the recorded bytes

Written 2026-12-18 against `5677e8324`. **This is not a blind registration.** The replay change
it describes had already been written and run: its own tests passed, and the S17 scenario as it
stood had been run against it in a scratch copy, where only the test pinning the old limitation
failed. The commit order shows only that this file was committed before that change. The delta
strings in the table below had not been measured by S17 when this was written; they are derived
from the server's code.

It replaces the two differences that `PREREGISTRATION-stream-helper.md` expected outside the
output. The scenario, server, oracle, verdict and registered output there are unchanged.

## Change to the scenario

The side log records, per call, each `content.delta` string, each tool-call argument delta
string and each final argument string, instead of a delta count and the final argument strings.

## Expected results

Verdict `faithful`, with no request and no connection during replay. The `stream_bytes` check is
equal, with 2 streams served and 2 byte for byte. Capture and replay both write exactly this side
log (`<p>` is the server's answer prefix for the capture phase, `capture`, in both):

| call | content deltas | argument deltas | argument strings |
|---|---|---|---|
| `q1` | `<p>-`, `answer:`, `q1` | `{"city":"Paris",` then `"days":2}` | `{"city":"Paris","days":2}` |
| `q2` | `<p>-`, `answer:`, `q2` | none | none |

## Controls (the check must be able to fail)

- The capsule without the recorded stream cuts: `stream_bytes` is `null`, the verdict is
  `not_compared`, and the server receives no request.
- The capsule with the argument style changed: `stream_bytes` is unequal, the verdict is
  `diverged`, and the server receives no request.

## Not covered

As before: the async helper, `response_format` parsing, several choices, a stream that fails
part-way, usage chunks and the Responses API helper. The check compares content and argument
strings, not ids, timestamps or chunks that carry neither.
