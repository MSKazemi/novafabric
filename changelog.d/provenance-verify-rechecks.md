---
section: Fixed
---

- **`nova provenance verify` compares each binding again** (experimental). It printed the verdict
  stored in `capsule.yaml`, so media replaced after `bind` still showed `hard_binding=ok` and passed
  `--strict`. An entry whose media or manifest is missing or changed is now not established. Pass
  `--manifest` again for a manifest bound from outside the capsule.
