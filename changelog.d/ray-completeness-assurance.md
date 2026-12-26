---
section: Added
---

- **A complete Ray attempts report now says whether it is verified (experimental).**
  `aggregate_ray_attempts` adds `completeness_assurance`: `verified` only when you declare the
  expected set trusted with `expected_set_trusted=True`, nothing outside that set is named, each
  operation shows one attempt and it succeeded, and every capsule used has a seal that covers its files and checks against a trust anchor you pin with
  `signer_ca_bundle` or `signer_public_key`; else `candidate-complete`. It is empty for `partial` and
  `unknown`, and `completeness` itself is unchanged.
