---
section: Fixed
---

- **The MCP `replay_support` tool says when it left out broken call lines** (experimental). A line
  of `model-calls.jsonl` or `tool-calls.jsonl` that is not valid JSON was skipped without a word.
  The answer now counts such lines per file in the optional field `skipped_lines`, and every mode
  carries the note `call_lines_not_read`.
