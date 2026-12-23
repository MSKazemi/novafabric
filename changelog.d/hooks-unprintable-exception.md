---
section: Fixed
---

- The OpenAI, Anthropic, MCP, Ollama and Google ADK capture hooks keep the record of
  a failed call when the exception's `__str__` raises; the message reads
  `(unprintable <type>)`.
