---
section: Added
---

- **Import of an exported Langfuse score file (experimental, Python API).**
  `novafabric.interop.langfuse_scores` maps records onto score records using subject and evaluator
  bindings you supply, and reports each record it cannot map. `import_langfuse_scores` appends them
  to a capsule's scores, graded `imported_unverified`; importing the same file again adds nothing.
  It makes no network call and keeps no comments or other free text. A score id that looks like a key
  is refused, a file with the scores of two Langfuse projects is refused, and with `project_id` only
  the scores of that project are mapped. Tested with
  a file from the public API of a self-hosted Langfuse 4.104.0; the export button of its web page was
  not tried.
  See [the guide](docs/integrations/langfuse.md#read-an-exported-score-file).
