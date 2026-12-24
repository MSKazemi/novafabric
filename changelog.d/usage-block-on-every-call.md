---
section: Added
---

- **Every new model-call record says which token counts the provider reported** (works
  today). `nova.usage` is now always written, with only the reported counts and `{}` when
  there was none, so a `0` in `gen_ai.usage.*` can be told from a count that was not sent.
  The Ollama, Bedrock and OpenAI Responses hooks wrote no block before, so their cached,
  reasoning and total counts now appear in `usage_totals`. The two older fields keep their
  values. `nova query` names the token sums that leave calls out
  (`partial_token_aggregates`), session totals count such calls, and the dashboard shows an
  unreported count as unknown. A capsule made before this version reads as it did.
