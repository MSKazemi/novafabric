---
section: Security
---

- **An empty generator no longer counts as a list of trusted keys (Python API).** With a generator, `map` or other
  iterator that yields no key as `trusted_public_pems`, `verify_bundle_archive` reported a valid bundle of any signer as
  `anchored`. `diff_cycles` used up an iterator given as `trusted_bundle_signers` and then
  accepted bundles of any signer. The keys are now read once, before anything is checked. Lists and tuples, and so the
  `nova` commands and the server, were not affected.
