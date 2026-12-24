---
section: Fixed
---

- **A report that skips a line of a capsule file now says so.** `nova cost estimate`, `graph agent`,
  `lineage export-prov`, `eval export-inspect`, `export-aibom`, `aibom generate`, `media list` and `energy attest`
  left out a line that is not a JSON object without a word, so a damaged capsule gave a result that looked complete.
  They now warn on stderr how many lines of which file are missing from the report; stdout, `--json` and the exit code
  do not change. `POST /api/lineage/export-prov`, `/api/compliance/export/aibom` and `/api/aibom/generate` answer
  the number as `skipped_lines`. `export-prov`, `media list` and `energy attest` also skip a line nested too deeply
  to parse, which stopped them with a traceback before.
