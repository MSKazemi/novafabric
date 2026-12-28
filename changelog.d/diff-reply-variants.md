---
section: Fixed
---

- **Fixed:** `nova diff` reports a changed refusal text, custom tool call or legacy
  `function_call` as `response_changed`. Before, such replies compared as identical and passed
  `--assert-no-regressions`. Custom and legacy calls are now recorded, by name and input, in
  `extensions["io.novafabric.other_tool_calls"]`. A pair with a tool call that was not recorded
  is no longer a clean pass: `--assert-no-regressions` exits `2` when nothing else differs.
  A baseline from an earlier version that called a Responses API custom tool recorded nothing
  about the call, so it now reads as changed (exit `1`) against an identical run: re-capture it.
  Re-capture a baseline from an earlier version too if a reply used the legacy `function_call` or
  a Chat Completions custom tool: the report says the call was not recorded and
  `--assert-no-regressions` exits `2`. With a custom tool it can exit `1`, because the older
  run's captured stderr holds the capture warning about the dropped call.
