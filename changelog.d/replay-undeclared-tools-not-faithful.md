---
section: Changed
---

- **A mocked replay in which an unrecorded tool ran live is no longer `faithful`, and names the
  tool** (experimental). It prints `[LIVE] tool call (undeclared: NAME)`, or `[LIVE?]` when it is
  not known whether the tool ran, and lists it in `replay_contract.tool_calls_undeclared`; the
  verdict is `not_compared`. The default exit code does not change, but `--require-faithful` exits
  `4`. **What to do:** record the tool with `record.tool` or the framework's `wrap_tools`, under the
  name the model uses, and capture again with `NOVA_CAPTURE_LEVEL=forensic`; or pass
  `--refuse-undeclared` to stop before it runs.
- **A replay names the recorded tools it does not intercept**, in the output and in
  `replay_contract.tool_calls_not_interceptable_tools` (experimental).
