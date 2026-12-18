---
section: Fixed
---

- **The `stream_bytes` replay check now covers the parts of a stream it left out in 0.114.0.**
  A chunk or block without a content or tool-call argument string is compared too, by field and
  type name: one that replay does not serve as it arrived (Anthropic `thinking`, signature and
  citation blocks, an extra delta field such as `refusal`) reads `not_compared`, never
  `faithful`. Ollama and Bedrock streams are compared as bytes, through a digest that holds no
  content: one replay cannot rebuild byte for byte reads `not_compared`. Bedrock's random
  padding field is ignored on both sides (tested against a local server that adds padding, not
  against AWS). **Capsules recorded before this change hold no such digest or chunk kinds:
  their streamed calls now read `not_compared`; record them again to compare.** The check
  covers where a stream was cut and how it was laid out, not the values in it, and its note
  says so.
