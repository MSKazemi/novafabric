---
section: Fixed
---

- `nova lineage time-travel` and `nova lineage export-graph --ref` accept a bare
  `name@version` for a local asset. `time-travel` now refuses an unknown ref with exit 1
  instead of showing no edges.
- `nova lineage export-graph --ref` warns on stderr when `--depth` leaves nodes out.
- PROV-O export (`nova kg build-provenance`, experimental) states `consumed`,
  `produced_by`, `replayed_from` and `depends_on` edges as `prov:used`,
  `prov:wasGeneratedBy`, `prov:wasInformedBy` and `prov:wasDerivedFrom` instead of
  `nf:relatedTo`, and no longer writes `derived_from` backwards.
- `nova validate`, `POST /api/runs/{run_id}/validate` and
  `nova dataset provenance-card --from-capsule` no longer split a `lineage.jsonl` record
  at a U+2028 inside a string.
