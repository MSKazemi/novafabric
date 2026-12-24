---
section: Added
---

- **A seal alert in the dashboard links to the capsule that failed (experimental).** The triage
  panel opens that capsule and its Integrity checks, found by its place in the capsule store. Before,
  the only link was to the run the failed capsule's own `capsule.yaml` names, which a changed capsule
  can set to any run; that link stays, marked unverified. When the capsule cannot be opened, or the
  server is too old to say, the panel gives the reason. `GET /api/alerts/recent` rows gain an
  additive, nullable `failed_run` field (`state`, `run_id`).
