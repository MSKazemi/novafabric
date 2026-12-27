---
section: Fixed
---

- **Capture keeps more of what a model reply states.** On raw HTTP (`httpx`, `requests`), Responses
  API and legacy completion replies now record the reply's model, token usage and finish reason. A
  Groq stream records its usage, and Perplexity reasoning counts and OpenRouter cache-write counts
  are recorded as `reasoning_tokens` and `cache_write_tokens`, no longer under `extra`. Perplexity
  counts reasoning beside the output, so a token total that expects it inside the output can now
  read "contradictory token counts" for such a call made through the OpenAI SDK.
- **The finish reasons `model_length`, `eos`, `insufficient_system_resource` and `aborted` are
  recorded as a value the schema allows.** The provider's own value is kept beside it, and mocked
  replay of an OpenAI Chat Completions call still serves that one. This holds for the SDK hook, raw
  HTTP and `nova api-proxy`.
- **A raw HTTP reply with status 200 that states an error is recorded as a failed call** (`status:
  error`). Mocked replay serves the recorded bytes as before. A reply whose body was not recorded
  is judged by its HTTP status alone.
- **A cut Anthropic SDK stream no longer records the placeholder output count** of its first event.
  The count stays unreported.
