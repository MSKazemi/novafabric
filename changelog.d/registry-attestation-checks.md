---
section: Fixed
---

- **MLflow model version checks no longer report more than they know (experimental).**
  `check_registered_model` does not ask another registry than the recorded one, and answers `same`
  only for an `http` or `https` address. `verify_model_version_attestation` refuses a signed statement
  that `attest_model_version` would not make. In the promotion dossier the status `attested` is now
  `signed_claim`, the statement's registry and workspace are shown, and `ModelVersionQuery` can name
  the expected ones.
