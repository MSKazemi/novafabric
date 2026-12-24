---
section: Fixed
---

- **Calling `Close` twice on the Go KMS keystore no longer panics.** A second call closed a channel that
  was already closed; it now only waits for the background rotation to end.
