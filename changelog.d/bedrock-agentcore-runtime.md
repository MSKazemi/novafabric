---
section: Added
---

- The Bedrock AgentCore adapter's `wrap_client` also takes a `boto3` `bedrock-agentcore` client
  and captures `invoke_agent_runtime` (experimental): one record per call in
  `agentcore-invocations.jsonl`, the response body passed through unchanged, bodies kept
  according to the capture level. Bedrock Agents Classic capture is unchanged. Tested with a
  fake client only, not against AWS.
