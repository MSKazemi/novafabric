---
section: Fixed
---

- **Fixed:** capture records `max_completion_tokens` (as `gen_ai.request.max_tokens`), tool
  definitions (`mcp_servers` and `toolConfig` included), `tool_choice`, `response_format`, the
  reasoning and `thinking` settings, `output_config` and `additionalModelRequestFields`, and
  `nova diff` compares them. Before, a change in any of them compared as identical and passed
  `--assert-no-regressions`. They are stored in `extensions["io.novafabric.request_settings"]`.
  Credentials in them (`authorization`, header, secret and environment values, keys named like a
  credential, URL userinfo and credential query values) are replaced before the record is written.
  That also covers the Bedrock request extension, where earlier versions replaced only what the
  secret scanner recognized: capsules already captured keep what they hold. A secret in a URL
  path, or in free text that no scanner rule recognizes, is kept. A capsule from an earlier
  version does not read as changed: the report notes what was not compared, so re-capture a
  baseline to compare it. For Bedrock Converse, `nova diff` now compares the recorded `system`,
  `toolConfig` and `additionalModelRequestFields`, in older capsules too, so a change between two
  existing captures is now reported.
