---
section: Fixed
---

- **Four more commands no longer report success on a damaged capsule.**
  `nova lineage emit-openlineage`, `lineage import`, `comment add` and `provenance bind` print an
  `error:` line, write nothing for that capsule and exit non-zero (1 for lineage, 2 for comment
  and provenance) when `capsule.yaml` is damaged or missing. `lineage import` still indexes the
  other capsules of a `runs/` directory.
  Upgrade step: a script that relied on exit 0 for such a directory now fails.
