---
section: Fixed
---

- **MCP 2026-07-28 input requests now get elicitation records.** Capture looked for the
  methods `elicitation/inputRequired` and `elicitation/inputResponses`, which the published
  revision does not define, so a real Multi Round-Trip Request had none. The `mcp` client
  hook and `nova mcp-proxy` now record one for each `inputRequests` entry of an
  `input_required` answer and each `inputResponses` entry of the retry, with its round and
  exchange id. The hook also records `inputResponses` and `requestState` on the retried
  request, which it left out. The new records are not counted as tool calls.
- **What a person types into an MCP elicitation is no longer stored.** The hook and both
  `nova mcp-proxy` transports keep each input key and its `action` and write `(withheld)`
  for the rest of the response; its record's `payload_digest` is keyed
  (`hmac-sha256:`, the installation's content-digest key) or left out, so a short value
  cannot be guessed from it. When that retry fails, the text of the error, which can quote what
  was typed, reads `(withheld)` too. Releases up to v0.122.0 of `nova mcp-proxy` stored the retry
  request as sent, under secret redaction only, which misses a password that matches no
  known pattern. Existing capsules are not rewritten: check them before sharing if a
  proxied server asked for secrets. Any other answer of a server, and what a workload puts into
  tool arguments, is stored as before. The capsule schema is unchanged.
