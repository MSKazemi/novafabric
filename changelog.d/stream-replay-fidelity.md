---
section: Fixed
---

- **A mocked replay of a streamed call no longer reads `faithful` when a content or tool-call
  argument string it serves differs from the recorded one.** Replay merged the content deltas
  into one and re-serialised tool-call argument strings. Capture now records where each string
  was cut and how argument strings were written (no content), and the new `stream_bytes`
  fidelity check compares content and tool-call argument strings, piece by piece, for OpenAI
  Chat Completions, the Responses API and Anthropic Messages (a difference reads `diverged`).
  Not checked: chunks without such a string (a role-only first chunk, for example) and their
  other fields; Anthropic `thinking`, signature and citation content; and Ollama and Bedrock
  streams (boundaries are kept where recorded, the bytes are encoded again).
