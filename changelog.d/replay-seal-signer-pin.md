---
section: Security
---

- **Replay and the safety case check the seal against the configured signer CA.** With a
  `ca_bundle` in `novaseal.yaml`, a seal by a signer that CA did not issue is now `invalid`, as
  `nova verify` reports it: `mocked` and `intervention` refuse the replay, and a safety case
  contests the seal. A NovaSeal config that cannot be loaded leaves a sealed capsule unverified.
