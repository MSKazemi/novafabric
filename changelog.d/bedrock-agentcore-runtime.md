---
section: Added
---

- The Bedrock AgentCore adapter's `wrap_client` also takes a `boto3` `bedrock-agentcore` client
  and captures `invoke_agent_runtime` (experimental): one record per call in
  `agentcore-invocations.jsonl`, the response body passed through unchanged, bodies kept
  according to the capture level. Mocked and intervention replay refuse
  these capsules, so a replay does not invoke the agent again. Bedrock Agents Classic capture
  is unchanged (its replay is not, see Changed). Tested with a
  fake client only, not against AWS.
