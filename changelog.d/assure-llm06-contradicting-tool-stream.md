---
section: Fixed
---

- **`nova assure` LLM06 no longer passes on a tool count the tool stream contradicts.** It
  computed the tool/model ratio from `capsule.yaml` alone, so twelve recorded tool calls with
  `tool_call_count: 0` passed. When `tool-calls.jsonl` shows more calls than the manifest
  counts, or has an unreadable line, a PASS or WARN is now SKIP. LLM06 now reads that file, so
  on a capsule whose seal does not cover it LLM06 is SKIP like the other checks.
