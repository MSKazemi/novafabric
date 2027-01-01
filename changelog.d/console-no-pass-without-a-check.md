---
section: Fixed
---

- **Console: nothing checked no longer reads as a pass** (experimental). A replay dry run whose
  capsule has no tool call, or whose policy report is missing or could not read every call, showed
  "all pass" in green. The knowledge graph audit of a graph with no node showed "No issues found",
  and a re-ingest that found no capsule was ticked as done. Each now says what was not checked.
