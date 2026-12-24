---
section: Added
---

- **Import of an exported Langfuse score file (experimental, Python API).**
  `novafabric.interop.langfuse_scores` maps records onto score records using subject and evaluator
  bindings you supply, and reports each record it cannot map. `import_langfuse_scores` appends them
  to a capsule's scores, graded `imported_unverified`; importing the same file again adds nothing.
  It makes no network call and keeps no comments or other free text. Written for Langfuse 4.104.0;
  not tried against a running Langfuse yet.
  See [the guide](docs/integrations/langfuse.md#read-an-exported-score-file).
