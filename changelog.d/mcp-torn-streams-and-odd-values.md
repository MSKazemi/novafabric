---
section: Fixed
---

- MCP evidence server (experimental): capsule results now name record streams that end in a
  partial record (`torn_streams`), so a cut-short capture no longer reads as complete.
- MCP evidence server: a very large number in a manifest, or a model call id that is not text,
  no longer makes a tool call fail. The same id no longer stops `nova replay --mode exact`
  from reporting its findings.
- MCP evidence server: `list_capsules` counts directories it cannot examine
  (`skipped_unreadable`), and a scope directory it cannot read is a `scope_unreadable` error
  instead of an empty list.
- MCP evidence server: `replay_support` keeps `capture_incomplete` and `capture_tampered` when
  another file it needs is unusable.
