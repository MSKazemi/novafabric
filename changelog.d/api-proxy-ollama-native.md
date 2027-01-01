---
section: Added
---

- **`nova api-proxy` reads Ollama's own API (experimental).** A call to `/api/chat` or
  `/api/generate` now records the prompt, reply text, tool calls, finish reason and token counts,
  streamed or not, as the `httpx` capture hook does. Before, the entry had no reply, and for
  `/api/generate` no prompt. A long reply is kept whole. An Ollama stream still reaches the client in one piece.
