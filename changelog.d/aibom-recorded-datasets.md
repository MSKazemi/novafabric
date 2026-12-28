---
section: Fixed
---

- **The AI-BOM lists the datasets a run recorded.** `nova export-aibom`, `nova aibom generate` and
  their `nova serve` routes read datasets only from a manifest key that capture does not write, so
  datasets recorded with `record.asset` or `record_asset_consumption()` were missing while the
  command reported success. They are now read from `assets.jsonl` and `lineage.jsonl` and listed
  once each. An unresolved reference is marked and gets no version or hash; an asset whose type no
  record holds is listed with `nova:asset_type` `not-recorded`. Lines and records that cannot be
  read are warned about and counted in the file. Data withheld for a `--pii-subject` capture is
  written as `[pii-withheld]`, and a masked name is marked as one that may stand for several
  assets. The file stays within the 16 MiB the dashboard reads; it, the command and the console
  say how many components did not fit. Regenerate an AI-BOM if you need its datasets:
  `nova aibom generate <capsule> --force`.
- **A run with no model call no longer gets an `unknown-model` component that reads as a captured
  model.** The AI-BOM then has no model component and says so in `metadata.properties`. Model data
  that needs a component (a model card, a model digest, a `--model-card` URI) is still written, on
  one marked as a placeholder. `--model-card auto` derives no URI for a model with no name.
