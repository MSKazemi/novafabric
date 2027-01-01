---
section: Added
---

- The Bedrock AgentCore adapter's `wrap_client` also takes a `boto3` `bedrock-agentcore` client and
  captures `invoke_agent_runtime` (experimental): one record per call in
  `agentcore-invocations.jsonl`, the response body passed through unchanged, bodies kept according
  to the capture level (a body over 1 MiB or one that is not UTF-8 text is not kept). Replay does
  not re-run these capsules, so it does not invoke the agent again. Bedrock Agents Classic capture
  is unchanged (its replay is not, see Changed). Tested with a fake client only, not against AWS.
