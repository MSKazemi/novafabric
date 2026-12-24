---
section: Fixed
---

- **The `airflow-dag` example refuses an empty `NOVA_DEMO_CA_BUNDLE` (experimental).** An empty value
  was read as "accept any signer". The check now answers `UNAVAILABLE` and the gate fails, with or
  without `NOVA_DEMO_REQUIRE_SEAL=1`. Unset the variable to accept any signer.
