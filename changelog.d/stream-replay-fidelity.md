---
section: Fixed
---

- **A mocked replay of a streamed call no longer reads `faithful` when a content or tool-call
  argument string it serves differs from the recorded one.** Replay merged the content deltas
  into one and re-serialised tool-call argument strings. Capture now records where each string
  was cut and how argument strings were written (no content), and the new `stream_bytes`
  fidelity check compares content and tool-call argument strings, piece by piece, for OpenAI
  Chat Completions, the Responses API and Anthropic Messages (a difference reads `diverged`).
  A chunk or block without such a string is compared too, by field and type name: one that
  replay does not serve as it arrived (Anthropic `thinking`, signature and citation blocks,
  an extra delta field such as `refusal`) reads `not_compared`, never `faithful`.
  Ollama and Bedrock streams are compared as bytes, through a digest that holds no content:
  one replay cannot rebuild byte for byte reads `not_compared`. Bedrock's random padding
  field is ignored on both sides (tested against a local server that adds padding, not
  against AWS). **Capsules recorded before this change hold no such
  digest or chunk kinds: their streamed calls now read `not_compared`; record them again to
  compare.** The check covers where a stream was cut and how it was laid out, not the
  values in it, and its note says so.
