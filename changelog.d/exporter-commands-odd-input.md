---
section: Fixed
---
- **Audit, AIBOM, lineage and evidence commands hold up against odd input.** `nova audit map`
  treats a custom profile's control id and title as text, not markup, and the `--format text`
  report spells out control codes. `nova aibom status` counts a too deeply nested `aibom.json`
  as invalid instead of stopping. `nova lineage … --with-facets` says when a column facet cannot
  be read. `nova evidence attest-replay --certify` cites no checkpoint file of another shape, and
  `nova evidence verify-sample` reports malformed counts without a traceback.
