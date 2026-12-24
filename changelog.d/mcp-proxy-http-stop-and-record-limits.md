---
section: Fixed
---

- **`nova mcp-proxy` (HTTP) no longer loses calls in flight when it is stopped** (experimental).
  SIGINT, SIGTERM or SIGHUP records them, as `NoResponse` when no response had arrived, and exits
  with 128 plus the signal number.
- **`nova mcp-proxy` bounds what it holds for a record** (experimental). Messages are forwarded
  whole. A stdio line, JSON answer or SSE event over 16 MiB is recorded without its content,
  marked `io.novafabric.record_truncated`, and refused by mocked replay.
