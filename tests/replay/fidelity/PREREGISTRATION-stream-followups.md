# Pre-registration: what `stream_bytes` may call equal

Written 2026-12-18 on top of `836f67597`, before any of the code it describes exists. The
commit that adds this file adds no test and no product change, so the order can be checked
in the history.

The rule under test: **the `stream_bytes` check is never equal for a part of a stream that
was not compared.** Every server here is a loopback server owned by the test. Each
expectation has a control in which the check must not be equal, or must be equal where a
check that always refused would fail.

## A. Chunks and blocks that carry no compared string

OpenAI Chat Completions, Responses API and Anthropic Messages.

| stream the server sends | expected verdict |
|---|---|
| a role-only first chunk, then content chunks | `faithful` (served as its own chunk) |
| role and the first tool call in one chunk | `faithful` (served as one chunk) |
| Responses API with a `response.in_progress` event | `faithful` |
| a chunk with a field replay does not serve (`reasoning_content`, `refusal`) | `not_compared` |
| Anthropic `thinking` with a signature, `redacted_thinking`, or a citation | `not_compared` |
| the same Anthropic stream without those blocks (control) | equal |
| a record that did not keep the chunk kinds | `not_compared` |

## B. Ollama NDJSON and Bedrock event streams

| stream the server sends | expected verdict |
|---|---|
| Ollama lines written compact, spaced, or with `<`, `>`, `&` escaped, each with its own `created_at` | `faithful`, and the served body equals the server's body byte for byte |
| an Ollama line with a field replay does not serve | `not_compared` |
| Bedrock `ConverseStream`, compact or spaced payloads | `faithful`, and the served body equals the server's body |
| Bedrock payloads with a padding field replay does not keep | `not_compared` |
| a record without the body signature | `not_compared` |

The record holds no content for this check: a signature over the line layout in which every
content string is replaced by its length.

### Amendments to registered scenarios

- **S19** (`PREREGISTRATION-bedrock-conversestream.md`): verdict unchanged (`faithful`).
  New: `stream_bytes` is equal, 2 streams served and 2 byte for byte.
- **S20** (`PREREGISTRATION-ollama-sdk.md`): verdict unchanged (`faithful`). New:
  `stream_bytes` is equal, 1 stream served and 1 byte for byte. The registered limitation
  (all four replayed chunks carry the final `created_at`) is expected to be gone: replay
  writes the same four timestamps as capture.

## C. The fragment limit, end to end

A Chat Completions stream of exactly 20000 fragments reads `faithful`. One of 20001 reads
`not_compared`, and `--require-faithful` exits `4`.

## D. A call that streams where the record did not, and the reverse

A record of a call without `stream=True` replayed with it, or the reverse, is the
divergence `stream_mismatch`: verdict `diverged`, the server receives no request.

## Not covered

Ids, timestamps and other fields of SDK chunks that carry text; recorded values changed
after capture; the generic wire surface; the async helpers.

## Amendments after review, before their code

Registered after the code above was written and reviewed, in a commit of its own.

- **B, padding.** Bedrock puts a random padding field, `p`, in its event payloads. It is
  noise, so both sides are compared without it: a padded stream reads `faithful`, and the
  served body differs from the server's only by that field. Control: the same padded stream
  with one more field replay does not serve reads `not_compared`.
- **D, records that do not say.** Only a record that says its response was not a stream
  diverges when asked to stream. Capture now says so for non-streamed OpenAI Chat
  Completions, Responses, Anthropic Messages and Ollama calls. A record made before that
  says nothing: it is served as asked, with no divergence, and reads `not_compared`.
  A failed call is not marked either way.
- **Verdict detail.** `stream_bytes` compares where a stream was cut and how it was laid
  out, not the values in it, and its note says so whenever the check is reported.
