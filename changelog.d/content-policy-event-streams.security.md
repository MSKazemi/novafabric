---
section: Security
---

- **The internal content policy covers the event streams and more names** (experimental; no released
  setting selects it, and a default run records what it did). A run under it withholds the content of
  network, file, approval, state, memory, guardrail, evaluator, reranker and retrieval events. Of a URL
  it keeps the scheme, host, port and known API route words. Error types, usage names and extension
  names that are free text, and nested adapter fields, are withheld too.
