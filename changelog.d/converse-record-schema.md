---
section: Fixed
---

- **A recorded Bedrock Converse call satisfies the model-call record schema.** The record keeps the request's
  content blocks as sent (`{"text": ...}`, `{"toolUse": ...}`), which have no `type`, so
  `model-call.schema.json` rejected it. The schema now also accepts a Converse block: an object with exactly one
  of the members AWS documents for `ContentBlock`. What capture writes is unchanged, records that were valid
  stay valid, and existing capsules need no change. A schema copy taken from an earlier release still rejects
  these records.
