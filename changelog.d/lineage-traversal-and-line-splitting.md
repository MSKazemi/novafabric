---
section: Fixed
---

- **Lineage provenance and blast radius finish on a densely connected graph, and say when the
  depth limit cut them.** The traversal visited every path, so its time grew exponentially with
  depth. `nova lineage provenance` and `blast-radius` now warn on stderr when nodes lie beyond
  `--depth`, and the four provenance and blast-radius API routes add a `truncated` field.
- **A U+2028 inside a JSON string no longer splits a record.** `nova experiment run` rejected such
  a dataset, `nova lineage import` skipped the capsule's whole lineage, and `nova query` left the
  capsule out as unusable.
