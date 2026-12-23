---
section: Fixed
---

- **The AI-BOM model card now follows the CycloneDX 1.7 schema (works today, without
  `--citations`).** A capsule manifest with `limitations` or `safety_notes` produced a BOM that
  failed the official schema. They are now written as
  `modelCard.considerations.technicalLimitations` and `.ethicalConsiderations`; update a consumer
  that read `modelCard.limitations` or `considerations.safetyRisks`. Output with `--citations`
  still adds a per-component `citations` key that the 1.7 schema does not allow.
