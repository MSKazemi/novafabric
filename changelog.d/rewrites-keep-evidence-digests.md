---
section: Fixed
---

- **Commands that rewrite a file of a never-sealed capsule keep `evidence_digests` up to date.**
  `nova redact`, the redact route of `nova serve`, `nova validate --schemas --write`, the copy made
  by `nova migrate`, and the writers of scores, energy receipts, asset records, facets and lineage
  list a rewritten file again, only when it matched its entry before the write. Propose such a capsule
  again afterwards. `nova export-c2pa` no longer overwrites a listed file, such as the marker of
  `nova capture --mark-provenance`: it exits 1 and asks for `--output` outside the capsule.
