---
section: Fixed
---

- **`nova evidence completeness` and `nova evidence bind --key` name the run by its `run_id`.** They
  used the folder name, so a report or attestation about a renamed capsule named a run that does not
  exist. The folder name is used only when `capsule.yaml` names no run, and a note on stderr says so.
  Attestations already written still verify. A script that compares the `run_id` of the report with
  the folder name must compare it with the `run_id` of `capsule.yaml`.
