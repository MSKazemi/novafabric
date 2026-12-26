---
section: Changed
---

- **The standards evidence matrix names the edition, kind, scope and publisher link of each row, and
  records a limit of the PROV-N export.** `nova lineage export-prov --format prov-n` writes
  `wasGeneratedBy` and `used` without the time or `-` marker that the W3C grammar requires, so a strict
  parser can refuse the document; PROV-JSON is not affected
  ([matrix](docs/standards-evidence-matrix.md)).
- **The dashboard guide says where each "About this console" value comes from**, and the upgrade guide
  lists the dashboard API contract of recent releases ([upgrade guide](docs/ops/upgrade-guide.md)).
