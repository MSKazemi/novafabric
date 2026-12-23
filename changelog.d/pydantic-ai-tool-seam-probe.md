---
section: Added
---

- **A compatibility probe for answering Pydantic AI tool calls from a capsule.** It runs against
  the real library when it is installed and skips otherwise. Mocked replay of Pydantic AI tools is
  still planned, not implemented: use `record.tool` on the function behind the tool.
