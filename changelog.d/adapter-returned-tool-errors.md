---
section: Fixed
---

- **A LangChain tool that returns a `ToolMessage` with `status="error"` is no longer recorded as
  `success`** (works today). The record is `status: error`, marked
  `io.novafabric.tool_returned_error` (additive), and mocked replay still serves the same message.
  An older NovaFabric refuses to serve such a record.
