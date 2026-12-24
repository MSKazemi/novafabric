---
section: Fixed
---

- **`nova lineage emit-openlineage` and `nova energy attest` check the seal, as the exports do** (works
  today). Both put out statements about a run whose seal had been removed or no longer matched the
  files, and exited `0`. They now exit `2` and write nothing. **What may change for you:** one such
  capsule in a `runs/` folder stops the whole `emit-openlineage` batch before anything is sent, and on a
  host whose `novaseal.yaml` does not load, capsules without a seal are refused too. Unsealed capsules
  are taken as before otherwise. `GET /api/lineage/{run_id}/emit-openlineage` sends nothing and still
  answers, with `seal_status`. It now also says when the seal could not be checked because the server's
  `novaseal.yaml` cannot be used (`seal_reason: seal_config_unusable`), and so does the dashboard panel.
