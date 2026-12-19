---
section: Fixed
---
- **`nova serve` refuses a body field of the wrong type with `422`.** Routes that
  take a plain JSON object used to read `"false"` as true (`all`, `force`,
  `include_training_mining`, `uses_biometrics` and others), read a string given
  for a list one character at a time (`capsule_ids`, `proposer_subjects`,
  `run_ids`), or answer `500` for a number where text belongs. Absent and `null`
  optional fields and unknown keys are accepted as before. `reindex-runs`,
  `rebuild-metadata-db` and `ratchet/rotate` now act only on the JSON boolean
  `"confirmed": true`; the string `"false"` used to confirm them.
