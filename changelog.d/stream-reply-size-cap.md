---
section: Changed
---

- A streamed reply from the OpenAI, Anthropic or Ollama hooks is now recorded up to 8 Mi characters,
  the same limit as the wire hooks, so a very long stream no longer grows memory without bound. Your
  code still receives every chunk. A longer reply is recorded from its start and marked
  `io.novafabric.response_truncated`, and a mocked replay that serves it warns that the reply is
  incomplete. An OpenAI Responses stream that ends with its final response is still recorded whole.
