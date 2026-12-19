---
section: Fixed
---

- **A sealed replay capsule verifies.** A mocked replay wrote `replay_result.yaml` into its
  replay capsule after sealing it, so `nova verify` failed that capsule. The file is now written
  before the seal, which covers it. Replay capsules sealed by 0.115.0 and earlier do not verify;
  re-run the replay to get a verifiable one.
