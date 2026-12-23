---
section: Fixed
---

- **OTLP trace ingest handles unusual but real exports correctly.** A `null` parent span id, trace id
  or span id no longer marks a run `partial`, and `null` span lists or names are read as empty. An
  unpaired surrogate in a key or name is stored as U+FFFD; before, the request could answer 500
  after the capsule was written. An end time no date can hold gives no duration, a token count over
  18 digits is not recorded as usage, a span that is both a guardrail check and a call is counted
  once, and a request with very many distinct attribute keys no longer takes quadratic time.
- **OTLP log ingest no longer loses records on bad input.** An unpaired surrogate in one record no
  longer fails the whole batch, a `scopeLogs` or `logRecords` value that is not a list is a 400
  instead of a 500, and a partial line left by an earlier crash or a short write no longer swallows
  the records written after it.
- **A Vercel AI SDK `LegacyOpenTelemetry` export with a tool call is no longer `success`.** Ingest
  does not map its `ai.toolCall.*` names, so no tool call record is written; the run is now
  `partial` with `tool_call_not_recorded`.
