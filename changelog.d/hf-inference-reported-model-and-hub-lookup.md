---
section: Changed
---

- **A Hugging Face model call now records which model its reply named.** The
  `io.novafabric.model_identity` block of a Hugging Face record carries `reported_model` read from a
  successful OpenAI-shaped reply (buffered or streamed), with `identity_source` `request_and_reply`; it
  stays `null` and `request_only` when the reply is an error, names no model, or has a shape the decoder
  does not know, and it is never copied from the request. `served_provider` is still `null`: no response
  field names the provider. A mocked replay records the same block, read from the served bytes. The
  block's other fields and every other provider's records are unchanged (experimental).
