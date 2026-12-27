---
section: Fixed
---

- **Lineage no longer joins unrelated runs through an empty id.** An event or edge whose endpoint id
  is missing or empty was stored as one shared node. `nova lineage consume` now counts such an event
  as malformed, the Evidence Fabric consumers dead-letter a `lineage_edge` event with an empty
  `from_ref` or `to_ref`, and the lineage stores refuse the edge: `nova lineage import` skips that
  capsule with a warning, and a migration skips the line or, from Parquet, writes nothing. An
  endpoint with neither a `kind` nor a `ref` is refused the same way, also before a JanusGraph store
  sees it. An endpoint that carries only its `ref` is now stored under that `ref`. An empty `event_id` no longer
  makes later events count as duplicates. `nova register` says how many empty dependency names it ignored. Shared nodes already written to a
  graph are not removed.
