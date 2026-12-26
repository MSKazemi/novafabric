---
section: Added
---

- **More offline conformance cases for the OpenAI-compatible and Gemini SDK surfaces** (works today). The tests now
  also cover async, streamed and tool calls, a 500, a stream cut part-way, a changed request, one call
  too many and an unsupported method, and check that an altered capsule or Evidence Bundle of such a
  run is rejected. They use synthetic payloads on a loopback server: no vendor API has been
  live-validated. The workload's tool function
  also keeps its own log: in mocked replay a `record.tool` function captured at forensic is served
  without running, and an undeclared one runs live and is reported (`--refuse-undeclared` stops it
  on the OpenAI SDK, not on Gemini REST).
