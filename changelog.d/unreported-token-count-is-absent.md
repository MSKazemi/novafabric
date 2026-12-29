---
section: Changed
---

- **Capture no longer writes 0 for a token count the provider did not report** (works today).
  `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` are now left out of a
  model-call record for a count that was not sent, including failed calls and records at
  reduced content levels. A reported 0 stays 0, and `nova.usage` says which counts were
  reported. Records written earlier are read as before. A tool that reads
  `model-calls.jsonl` itself must allow the two fields to be absent, and a validator needs
  the current `model-call.schema.json`.
