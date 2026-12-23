---
section: Fixed
---

- **`nova kg attack-path`, `blast-radius` and `detect` read the entities of captured lineage
  (experimental).** Edges written by `nova capture` identify endpoints by `run_id`, `asset_ref` or
  `artifact_ref`, which these commands and their `/api/kg/*` routes ignored: all runs were one node
  and all assets another, so queries answered "no path" or "no blast radius" and `detect` showed
  `? → ?`. Delete a graph that `nova kg build` wrote before this fix, then build it again.
- **An empty or short `nova kg` answer says why (experimental).** An entity the lineage does not
  name, a capsule with no edges and a depth that leaves entities out are stated. A `CAPSULE_DIR`
  that does not exist exits `2` instead of reporting "no path", and `--max-depth` outside `1`–`30`
  is a usage error (`422` on the API) instead of a traceback or a `500`.
