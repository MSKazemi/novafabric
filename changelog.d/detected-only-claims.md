---
section: Fixed
---

- **The HIPAA Safe Harbor proof no longer reads as if a redacted category were fully masked.**
  `redacted` means that at least one detected instance was masked, and other instances may remain
  in clear text; `legal_disclaimer` and `limitations` now say so. `evidence_status` is now always
  `incomplete`, because detection records are all the exporter reads: it was `complete` whenever
  every redaction file present could be read, also when there was none. If a script waits for
  `complete`, check `unreadable_files` instead to learn whether every file was read. The
  `nova export-hipaa-proof` summary line says the same and prints `evidence_status`.
  `proof_digest` values differ from earlier releases for the same capsule.
- **The GDPR RoPA entry no longer presents detected categories as the personal data categories.**
  `personal_data_categories` is listed in `missing_fields` unless the operator declared it
  (Python API, `operator_config`), so an entry without the declaration is `partial`. The list
  still holds what redaction detected when nothing is declared. New fields:
  `personal_data_categories_source` (`operator_declared`, `detected_only` or `not_examined`) and
  `detected_personal_data_categories`, in JSON-LD `nova:personalDataCategoriesSource` and
  `nova:detectedPersonalDataCategories`.
- **The Art. 12 report (Python API) no longer counts NovaFabric's own capture or import span as
  a recorded event.** For a run with no model call, no tool call and no other span,
  `traceability`, `automatic_event_recording`, the three Art. 12(2)(a)-(c) rows and
  `authority_log_access` are now `missing`. Runs with recorded calls, and the agent, step and
  tool spans of the SDK and the adapters, are read as before.
