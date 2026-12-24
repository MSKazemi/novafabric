---
section: Changed
---

- **A mocked replay in which an unrecorded tool ran live is no longer `faithful`, and names the
  tool** (experimental). When a served model reply asks for a tool the capsule holds no result
  for (a plain function, a framework's own tool, Anthropic's `bash`), the workload runs it
  itself. Such a replay read `faithful` with `0 live`. It now prints `[LIVE] tool call
  (undeclared: NAME)`, or `[LIVE?]` when it is not known whether the tool ran, lists it in
  `replay_contract.tool_calls_undeclared`, and the verdict is `not_compared`; a difference is
  still `diverged`. The replay is not refused and its default exit code does not change, but
  `--require-faithful` exits `4` and a re-performance attestation is `not-compared`. **What to
  do:** record the tool with `record.tool` or the framework's `wrap_tools`, under the name the
  model uses, and capture again with `NOVA_CAPTURE_LEVEL=forensic`; or pass `--refuse-undeclared` to stop before it runs.
  A tool call the workload never answers is `[LIVE?]` and `not_compared` too, even if nothing
  ran, because replay cannot tell. Structured output that forces its one tool, OpenAI Agents SDK
  hand-offs and MCP tools under a prefixed name (`server__tool`) keep `faithful`. With a single
  `_` or `-` as in `server_tool` it is not known which tool was meant, so that is `[LIVE?]`. This covers the served SDK
  calls and replies served by the generic wire layer (Gemini REST, Mistral, any raw HTTP call
  in a known reply shape). A function called with no model reply naming it, or named in another
  provider's reply shape, is still not seen.
- **A replay names the recorded tools it does not intercept**, in the output and in
  `replay_contract.tool_calls_not_interceptable_tools`; before, it only counted them
  (experimental).
