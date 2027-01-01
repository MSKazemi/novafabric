---
section: Fixed
---

- **Documentation corrected where it promised more than the code does.** `--hermetic` under
  bubblewrap leaves a Unix socket file on a visible path reachable. Encryption at rest does not
  cover `nova server`'s S3 capsule store. The Docker runner does not restrict `network=host` or
  `extra_volumes`. The cluster-scale tutorial no longer describes the Postgres, object-storage and
  signing-collector pipeline as shipped. Smaller corrections cover assurance-case evidence, audit
  trail maturity, the escape-hatch list, secret-scan limits, the crypto inventory and the variables
  a PBS job receives. No behaviour changed.
