---
section: Fixed
---

- **`create_app()` refuses `NOVAFABRIC_SERVE_TENANCY=multi` the same way `nova serve` does.**
  An app built directly used to start in that mode; it now raises
  `MultiTenancyUnavailableError`. The refusal and `GET /api/doctor` also name the stores they
  had left out, among them the audit log and the events log behind the recent alerts and the
  alert digest, the API keys, the promotion policies and proposals, the evidence bundle folder
  and the scores. Single-tenant use, the default, is unchanged.
