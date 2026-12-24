---
section: Fixed
---

- **`nova lineage emit-openlineage` and `nova energy attest` do not read a file added after sealing** (works
  today), as the exports do not. Such a file, for example a later `lineage.jsonl`, `eval_result.json` or
  `energy-receipts.jsonl`, went into the events or the receipts as if the seal covered it. A `note:` on stderr
  now names it. The capsule hash that `--with-facets` sends no longer changes when a file is added after
  sealing. An unsealed capsule is read whole, as before.
- **An export of a sealed capsule named through a link leaves files added after sealing out** (works today).
  `nova lineage export-prov` and `nova export --html` said that such a file was not exported, and exported it.
