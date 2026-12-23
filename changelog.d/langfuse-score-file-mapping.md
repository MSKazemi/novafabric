---
section: Added
---

- **Offline mapping of an exported Langfuse score file (experimental, Python API).**
  `novafabric.interop.langfuse_scores` maps records onto score records using subject and evaluator
  bindings you supply, and reports each record it cannot map. It makes no network call, writes
  nothing and keeps no comments or other free text. Not tried against a running Langfuse.
  See [the guide](docs/integrations/langfuse.md#read-an-exported-score-file).
