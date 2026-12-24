---
section: Fixed
---

- **`nova lineage export-prov` states captured lineage the right way round.** A consumed asset was exported as
  derived from the run, the run as derived from its outputs, and a replayed or dependent node the wrong way round.
  `consumed` is now `used`, `produced_by` is `wasGeneratedBy`, and `replayed_from`, `derived_from` and `depends_on`
  derive the source from the target. All artifacts were one `nf:artifact` entity, and assets of two registries one
  entity; each now has its own id, so asset and artifact ids changed (works today). Export again to correct an
  earlier PROV document.
- **A U+2028 in a lineage record no longer drops it** from the PROV or OpenLineage export.
- **`nova kg build-provenance` keeps captured nodes apart.** Every run had one node id, as did every
  artifact and every asset, so a `replayed_from` edge related a run to itself (experimental).
