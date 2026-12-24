---
section: Fixed
---
- **The Go collector refuses its development key when `NOVAFABRIC_ENV` is `prod`** (works today).
  Only `production` was refused; `prod`, in any letter case, signed with the key and logged a
  warning. With `fail_open: true` a refused key became unsigned batches; now the collector does not
  start. **Stops at start now:** a collector with `local_wal: true` and `NOVAFABRIC_ENV=prod`, or
  with `production` and `fail_open: true`. Set `local_wal: false` and `fail_open: true` to forward
  unsigned (there is no production signer yet), or another `NOVAFABRIC_ENV` on a development host.
  `novafabric-verifier --local-wal` refuses `prod` too. No chart, Compose file or playbook in this
  repository sets either value.
- **The single-host Ansible role refuses a `novafabric_` variable it does not have** (experimental).
  A misspelt `novafabric_rate_limits_enabled` left the limits off without a word. The play now stops
  before it changes the host and names the closest variable. **Stops now:** an inventory with a
  misspelt name, `novafabric_tls_enabled` (which never turned TLS on), or your own helper variable
  with that prefix; rename or remove it.
- **`NOVA_CAP003_ENABLED=1` or `yes` is logged as not turning the PII split on** (works today); only
  `true` does.
