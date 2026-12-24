---
section: Added
---

- **Import of an exported Langfuse score file (experimental, Python API).**
  `novafabric.interop.langfuse_scores` maps records onto score records with subject and evaluator
  bindings you supply, and reports each record it cannot map. `import_langfuse_scores` appends them,
  graded `imported_unverified`. It makes no network call, keeps no free text and refuses a file with the
  scores of two Langfuse projects. Tested with a file from the public API of a self-hosted Langfuse
  4.104.0, not with the web page's export button
  ([guide](docs/integrations/langfuse.md#read-an-exported-score-file)).
