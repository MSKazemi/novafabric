---
section: Fixed
---
- **An unknown output format is refused, not read as the default.** `nova audit report`,
  `ledger status`, `mcp risk-report` and `energy report --format`, `prompt diff --output-format`,
  and `kg query`, `kg audit`, `kg entity-queue list` and `kg entity-queue stats --output` now exit 2 and name
  the values they take. Before, a mistyped value printed the default format with exit 0.
- **`nova lineage provenance` and `blast-radius` keep `--output json` parseable with
  `--with-facets`.** The column facets were printed after the JSON on stdout; they go to stderr.
