---
section: Added
---

- **`nova query` and `nova view run` say when a score figure hides a disagreement or an import**
  (experimental). Over `score[<name>]` they note scores of one name that differ on the same subject,
  and human scores imported from another tool, on stderr or in the `score_caveats` field of the query
  JSON. No number or exit code changes. The query index is rebuilt once after the upgrade.
