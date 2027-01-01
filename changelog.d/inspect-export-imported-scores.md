---
section: Fixed
---

- The Inspect export marks a score imported from another tool with `dev.novafabric.imported`, states
  the source on numeric and boolean capsule-level entries too, and counts imported human scores in
  the export notes (experimental). An aggregate the export computes over sample scores carries
  neither the source nor that mark. Capsule-level entries restored from an imported Inspect log, and
  an imported `.eval` archive written back unchanged, carry neither. Before, imported MLflow
  feedback read as `human` feedback given here.
