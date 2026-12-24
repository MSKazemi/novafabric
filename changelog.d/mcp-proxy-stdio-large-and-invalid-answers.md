---
section: Fixed
---

- **`nova mcp-proxy` in stdio mode forwards large answers without the delay it added.** It read the server's output one
  byte at a time, so an answer of 4 MB took several seconds.
- **An MCP answer with bytes that are not valid UTF-8 is recorded as the answer, not as `NoResponse`.** The invalid bytes
  read `U+FFFD` in the record; what is forwarded is unchanged.
