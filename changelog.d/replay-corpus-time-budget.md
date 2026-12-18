---
section: Changed
---

- **CI now fails if the replay fidelity tests take five minutes or more.** The `golden-capsule`
  job adds up their own durations from the serial run; the other tests in the same step do not
  count, and a report without those durations fails too.
