---
section: Fixed
---

- **The AI-BOM lists the datasets a run recorded.** `nova export-aibom`, `nova aibom generate` and
  their `nova serve` routes read datasets only from a manifest key that capture does not write, so
  datasets recorded with `record.asset` or `record_asset_consumption()` were missing while the
  command reported success. They are now read from `assets.jsonl` and `lineage.jsonl` and listed
  once each. An unresolved reference is marked and gets no version or hash; an asset whose type no
  record holds is listed with `nova:asset_type` `not-recorded`. Lines and records that cannot be
  read are warned about and counted in the file. Regenerate an AI-BOM if you need its datasets:
  `nova aibom generate <capsule> --force`.
- **A run with no model call no longer gets an `unknown-model` component.** The AI-BOM then has no
  model component and says so in `metadata.properties`. `unknown-model` now stands only for model
  calls that name no model, and is marked as such.
