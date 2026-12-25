---
section: Added
---

- **One page says what NovaFabric can do.** [`docs/capabilities.md`](docs/capabilities.md) lists
  every `nova` command with its maturity, dashboard panel, HTTP route and Python entry point, and
  the server operations no command does. It is generated; a docs test fails when it is stale. The
  dashboard's command registry no longer claims a panel for `nova server api-key create`, `revoke`
  and `rotate`, or for `issue-token` and `revoke-token`, nor for `db upgrade`,
  `server flush-jwks-cache`, `promote propose` and `promote approve`; it names one for `eval agent`, `kg query`, `kg audit`, `ledger verify` and
  `seal sign`, and marks as limited the controls that do less than their command, among them the
  Storage rebuild. `erasure request` and `erasure status`, which refuse to run, are listed as
  planned.
