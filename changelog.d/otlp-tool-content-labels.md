---
section: Security
---

- **OTLP trace ingest no longer keeps short strings and numbers from tool arguments and results by
  default.** `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result` were described like chat
  messages, so a value of up to 64 characters under `role`, `finish_reason`, a part's `type` or a
  tool call's `id` or `name` was stored as text, and a result sent as a number or a boolean was
  stored as it was. Now only the type, item count, character count and keyed digest are kept, under
  `otlp.content_withheld`. `NOVA_CAPTURE_LEVEL=forensic` and `air_gapped` still store the content,
  and a number now gets a digest there too. Capsules ingested before do not change.
