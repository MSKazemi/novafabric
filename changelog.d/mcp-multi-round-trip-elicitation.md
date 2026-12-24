---
section: Fixed
---

- **MCP 2026-07-28 input requests now get elicitation records.** Capture looked for the
  methods `elicitation/inputRequired` and `elicitation/inputResponses`, which the published
  revision does not define, so a real Multi Round-Trip Request had none. The `mcp` client
  hook and `nova mcp-proxy` now record one for each `inputRequests` entry of an
  `input_required` answer and each `inputResponses` entry of the retry, with its round and
  exchange id. The hook also records `inputResponses` and `requestState` on the retried
  request, which it left out. That content is redacted like tool arguments: a secret a user
  types that matches no known pattern is stored as typed. The new records are not counted
  as tool calls. The capsule schema is unchanged and existing capsules are not rewritten.
