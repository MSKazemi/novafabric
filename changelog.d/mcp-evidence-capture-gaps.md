---
section: Added
---

- **The evidence MCP server now says when a capsule's call counts cannot be trusted** (experimental).
  `get_capsule_summary` and `diff_capsules` return `capture_gaps`, for example
  `wire_capture: unavailable` for a `--runner kubernetes` capture, so an agent no longer reads its
  zero call counts as "no calls were made".
