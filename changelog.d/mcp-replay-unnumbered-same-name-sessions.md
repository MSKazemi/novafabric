---
section: Changed
---

- Mocked replay of a capsule whose MCP records hold no connection number (an earlier release, or
  `nova mcp-proxy`) no longer reports `faithful` when two sessions to servers of one name are open at
  once and the recorded results differ: it cannot know whose result is whose. Such a replay now ends
  `not_compared`, and `--require-faithful` exits 4 (experimental). The same
  applies when only some of the records hold no number.
