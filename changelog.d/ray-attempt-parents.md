---
section: Added
---

- **Ray attempt grouping (experimental) names a linked parent that is not in the set.**
  `aggregate_ray_attempts` reports it in `missing_parent_run_ids` and says `partial`, never
  `complete`. A known gap now gives `partial` also when you declare no expected set. The driver's
  own capsule is accepted when a Ray capsule links to it. See
  [the guide](docs/integrations/ray-core.md#grouping-attempts-experimental).
