---
section: Added
---

- **A tutorial and demo for using NovaFabric next to Langfuse (experimental).** It captures and
  verifies one run with a mock model, exports its call metadata to a local stand-in receiver and
  shows that a changed sealed record is refused; it needs no API key and no Langfuse server
  ([tutorial](docs/tutorials/use-novafabric-with-langfuse.md)). It says which parts
  are released and which were tested against Langfuse (Langfuse Cloud was not), sends a run to a
  Langfuse on the same machine, and shows how a captured run differs from one imported from Langfuse
  SDK spans. The Langfuse import line in the comparison page is updated to the current SDK.
