---
section: Added
---

- **Experimental: the promotion dossier can join the records about one model version**
  (`build_dossier(..., model_version=..., evaluation=...)`, Python only). It checks the signed MLflow
  model-version statement, runs the report-only evidence gate for experiments that include the
  candidate capsule (each of their capsules must verify with the trust anchors you pass), and shows its
  human scores next to the approver. Item capsules that are not anchored are counted in the gaps.
  A signal with no answer stays in `not_assessed`, and tool behaviour rules always do, however good the scores are.
