---
section: Fixed
---
- **`nova server start` no longer ignores a protection that is configured but not on** (works
  today). It refuses TLS paths without `tls.enabled` (it served plain HTTP), a step-up age without
  `step_up.enabled`, a misspelt TLS, step-up or API-key variable, and a second `tls`, `step_up` or
  `api_keys` block in the YAML. It warns about other unknown `NOVAFABRIC_SERVER_*` variables, rate
  limits or quotas without `rate_limits.enabled`, and secret files other users can read. `nova
  doctor --check-server` reports the same problems and names the key. A server that started with
  one of the refused settings now exits `2`; state `enabled: false` to keep it off.
- **A bad `NOVA_API_KEY_ROTATE_OVERLAP_S` is refused** (works today). `5m` used to mean 24 hours
  without a word, so the old key stayed valid for a day.
- **The Helm chart refuses unknown keys in `networkPolicy` and `externalDatabase`** (works today),
  and a misspelt `networkPolicy`, which left the policy off.
