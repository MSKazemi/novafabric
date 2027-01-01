---
section: Fixed
---

- **An imported trace no longer counts one model call twice.** When a framework's span and the
  SDK's span under it report the same reply (`gen_ai.response.id`), OTLP trace ingest keeps both
  records and counts the call, its tokens and its cost once.
