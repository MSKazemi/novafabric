---
section: Fixed
---

- **Fixed:** `nova diff` reports a changed refusal text, custom tool call or legacy
  `function_call` as `response_changed`. Before, such replies compared as identical and passed
  `--assert-no-regressions`. Custom and legacy calls are now recorded, by name and input, in
  `extensions["io.novafabric.other_tool_calls"]`. A pair with a tool call that was not recorded
  is no longer a clean pass: `--assert-no-regressions` exits `2` when nothing else differs.
