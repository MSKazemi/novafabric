---
section: Fixed
---

- **A Bedrock AgentCore run whose stream carries a `failureTrace` is no longer recorded as
  `success`** (works today). It is `failure` with `error.type: BedrockAgentFailureTrace`; the
  failure reason is kept only at a payload capture level. A collaborator agent's failure that
  an answer follows stays `success`. The events your code reads are unchanged.
