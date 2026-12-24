---
section: Changed
---

- **A mocked replay whose network observation has a gap is no longer `faithful`** (experimental).
  When `network_observation_coverage` is `partial` or `none`, the fidelity verdict is now
  `not_compared`, with a reason that names the gap; a real difference is still `diverged`, and
  `--require-faithful` still exits `4`. **What to do:** a script that treats every verdict other
  than `diverged` as a pass must check for `faithful`. Stored results keep the verdict they
  recorded.
