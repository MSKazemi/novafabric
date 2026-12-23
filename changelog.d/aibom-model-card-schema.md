---
section: Fixed
---

- **The AI-BOM model card now follows the CycloneDX 1.7 schema (works today).** A capsule manifest with `limitations` or `safety_notes` produced a BOM that
  failed the official schema. They are now written as
  `modelCard.considerations.technicalLimitations` and `.ethicalConsiderations`; update a consumer
  that read `modelCard.limitations` or `considerations.safetyRisks`.
