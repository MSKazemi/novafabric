---
section: Added
---

- **Experimental: mocked replay serves Pydantic AI function tools from the capsule.** Pass
  `novafabric.adapters.pydantic_ai.make_tool_capability()` to the `Agent`: `nova capture` records
  each tool call, and `nova replay` returns the recorded result without running the tool. A missing
  answer or a changed argument is refused before the tool runs. Approval checks and
  `before_tool_execute` hooks still run. Checked with `pydantic-ai-slim` 2.84.0 only; the limits are
  in the [CLI reference](docs/cli-reference.md#pydantic-ai-adapter).
