---
section: Changed
---

- **CI now times the replay fidelity tests.** The `golden-capsule` job adds up their own
  durations from the serial run: it warns at five minutes and fails at seven and a half. The
  other tests in the same step do not count, and a report without those durations fails.
