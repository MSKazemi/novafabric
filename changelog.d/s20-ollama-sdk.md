---
section: Added
---

- **The replay-fidelity corpus covers the Ollama Python SDK** (S20): one non-streamed chat with a
  tool call and one streamed chat through `ollama.Client`, against a loopback server. Mocked replay
  reproduces the text, thinking, tool call, counts and chunk boundaries with no live call. One
  measured limitation: every streamed chunk is served with the final chunk's `created_at`, so
  per-chunk timestamps are not reproduced (works today for this scope; `AsyncClient`, `generate`,
  `embed` and interrupted streams are not scored).
