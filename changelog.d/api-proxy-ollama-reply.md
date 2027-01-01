---
section: Fixed
---

- **The docs now say what `nova api-proxy` records for Ollama's own API.** It keeps no reply text or
  token counts for `/api/chat` and `/api/generate`, and no prompt for `/api/generate`. The
  multi-agent tutorial pointed Ollama agents at the proxy without saying so; Ollama's
  OpenAI-compatible `/v1` endpoint through the proxy is recorded in full.
