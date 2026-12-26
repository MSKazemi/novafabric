---
section: Security
---

- **`legal_hold: true` on a retention binding now keeps what it matches from every destroying path,**
  not only from the sweep of its own registry: `nova capsule delete`, the server delete and erasure
  routes, `nova pii erase`, the sweeps of other registries, `nova redact`, `nova migrate-schema` and the
  other commands that replace a file of a capsule, the key replay of `nova restore` and the deletion of a
  tenant key. A refusal names the hold as `binding:<registry>/<binding id>`, and what cannot be read
  holds: a capsule with two manifests is held when either matches, and a key is kept while the PII
  pepper is missing or wrong or a capsule store is not there. A mistake in a binding that cannot hold
  blocks nothing outside its own sweep; one in a binding that could hold blocks every delete and file
  change. A killed capture cannot be matched, so `nova doctor --recover` leaves it unredacted while such
  a binding is enabled ([how to proceed](docs/cli-reference.md#binding-recover)). A refused change over `nova serve` no longer names a policy
  file of the server (experimental; [CLI reference](docs/cli-reference.md#binding-legal-hold)).
