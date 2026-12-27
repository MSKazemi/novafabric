---
section: Fixed
---

- **Fixed:** capture records `max_completion_tokens` (as `gen_ai.request.max_tokens`), tool
  definitions, `tool_choice`, `response_format` and the reasoning settings, and `nova diff`
  compares them. Before, a change in any of them compared as identical and passed
  `--assert-no-regressions`. They are stored in `extensions["io.novafabric.request_settings"]`
  and masked like the rest of the capsule. A capsule from an earlier version does not read as
  changed: the report notes what was not compared, so re-capture a baseline to compare it.
  For Bedrock Converse, `nova diff` now compares the recorded `system`, `toolConfig` and
  `additionalModelRequestFields`, in older capsules too, so a change between two existing
  captures is now reported.
