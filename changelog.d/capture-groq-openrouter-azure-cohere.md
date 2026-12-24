---
section: Fixed
---

- Capture (works today): `httpx`/`requests` calls to Groq (`api.groq.com`), OpenRouter
  (`openrouter.ai`, `eu.openrouter.ai`), Perplexity (`api.perplexity.ai`) and Azure resource hosts
  (`*.openai.azure.com`, `*.services.ai.azure.com`) now leave a model-call record, including the
  request messages and, unless `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off`, the response. Before, they
  left only a network event or nothing. Calls to these hosts are now captured like other model calls:
  prompts and responses follow the existing capture settings. A registry override file replaces the
  vendored list.
- Capture (experimental): a record of Cohere's native `/v2/chat` call now carries the reply's token
  counts and finish reason, and the request's `p` and `k` as top_p and top_k. Before, the counts
  were zero.
