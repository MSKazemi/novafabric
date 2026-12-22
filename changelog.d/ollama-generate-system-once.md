---
section: Fixed
---

- **An Ollama `/api/generate` call records its system prompt once.** A request with a `system` and a `prompt` was captured with the system message twice. It is captured once now. Captures made before this fix still compare as the same request; a changed system prompt is still reported as a difference.
