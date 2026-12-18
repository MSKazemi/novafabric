---
section: Changed
---

- **The replay docs now say what the Anthropic, Hugging Face and Responses stream claims rest
  on.** Anthropic non-streamed and async `create` and recorded Anthropic errors are labelled
  experimental: they are tested against a stand-in `anthropic` package only. A sync text
  stream is tested against the real SDK in CI and stays "works today". The Hugging Face page
  says its real-library tests are skipped in CI. A replayed Responses API stream's lifecycle
  events are rebuilt, so the sequence can differ from the delivered one. Ollama through
  `requests` is served (the page said it was not).
- **The golden-capsule job scores three more surfaces:** a recorded OpenAI SDK rate limit
  (S22), OpenAI Responses `failed` / `incomplete` responses and a stream with an `error`
  event (S23), and a raw `httpx` call to a registry model host with no SDK (S24).
- **Documented replay limitations are strict xfail tests** (`tests/replay/test_documented_replay_limitations.py`):
  each names the sentence of the replay page that admits it and fails the run when it is fixed
  without removing the mark.
