---
section: Fixed
---

- **Fixed:** `nova diff` compares the request settings that change what a model may do: tool
  definitions (`mcp_servers` and `toolConfig` included), `tool_choice`, `response_format`,
  `max_completion_tokens`, the reasoning and `thinking` settings, `output_config`,
  `additionalModelRequestFields` and the Bedrock Converse system prompt. Before, a change in any
  of them compared as identical and passed `--assert-no-regressions`. Capsules hold a keyed
  digest of each setting, never its value, so `nova diff` names the changed setting and cannot
  show the change. Digests made under different content-digest keys are not comparable: the report
  says so, lists the settings in `request_settings_other_key`, and the exit code follows the other
  comparisons. CI runners that keep no `NOVAFABRIC_HOME` need the shared key step in the CLI
  reference, or a changed tool definition passes the gate there. A capsule from an earlier
  version does not read as changed: the report notes what was not compared, so re-capture a
  baseline to compare it. Two capsules that are both from an earlier version get no such note
  and their settings are not compared (Bedrock Converse captures excepted). A Bedrock Converse
  record minimized by the internal, experimental content preview before this version committed to
  the request as sent, so it reads as changed against an identical new run: re-capture it.
- **Changed:** a Bedrock Converse capture keeps keyed digests of `system`, `toolConfig` and
  `additionalModelRequestFields` in `extensions["io.novafabric.bedrock.request"]`, no longer
  their values. Capsules already captured keep what they hold.
