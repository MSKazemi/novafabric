---
section: Security
---

- **The MCP evidence server no longer presents tampered or incomplete evidence as good.**
  `get_capsule_lineage` compares `lineage.jsonl` with the signed manifest, reports the result in
  `seal_check`, and returns no edges for a file changed or added after sealing. The summary,
  diff and lineage tools refuse a sealed manifest whose signature does not verify, and every
  capsule tool reports `capture_incomplete` and `capture_tampered`, so a capture stopped part way
  no longer reads as a successful run. `verify_capsule` returns `valid: false` for an incomplete
  capture, names files the seal does not cover (`not_covered_by_seal`), and no longer quotes a
  capsule file in a parser error. A seal that was deleted or renamed away with no record
  explaining it reads as `tampered: true`, the verdict the exports act on, not only as
  unsealed; to tell a deleted seal from one never made the server reads this host's NovaSeal
  log, read-only. All new fields are additive
  ([evidence server guide](docs/integrations/mcp-evidence-server.md)).
