---
section: Changed
---

- **NovaFabric limits how far a YAML file may expand.** Anchors, aliases and merge keys keep
  working. They may add at most 250,000 values and characters to a file (or as much as the file
  itself holds, if that is more), collections may nest at most 100 levels, and an alias may not
  refer to a node that contains it. A capsule, bundle or configuration file over a limit is refused
  with `YAML document refused: ...`: commands exit with an error, `nova serve` and `nova server`
  answer with a 4xx status, and `nova verify` does not accept a sealed capsule whose
  `capsule.yaml` is refused. The limits are not configurable; write a refused file out without the
  aliases.
