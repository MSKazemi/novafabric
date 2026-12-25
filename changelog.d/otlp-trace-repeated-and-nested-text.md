---
section: Fixed
---

- **OTLP trace ingest reads shared scope text once.** The time to import an export no longer
  grows with the length of a scope block's name, version or schema URL times its number of
  spans.
- **A run imported from OTLP stays readable when a JSON attribute holds half a surrogate pair.**
  Message labels and invocation parameters parsed from JSON text now carry U+FFFD in its place,
  as other attribute text already does. Capsules written before this change are not rewritten.
