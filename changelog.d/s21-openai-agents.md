---
section: Added
---

- **The replay-fidelity corpus covers the OpenAI Agents SDK** (S21): one `Runner.run_sync` with a
  function tool passed through `wrap_tools`, over the Responses API against a loopback server, at
  the `forensic` level. Mocked replay reproduces the messages, tool call, tool result, response ids
  and token totals with no live call, and the tool body does not run. Three measured limitations:
  message and function-call item ids are rebuilt, the function call's argument string is written
  again (`{"x":21}` comes back as `{"x": 21}`), and cached and reasoning token counts read zero
  (works today for this scope; streamed runs and the other Agents SDK features are not scored).
