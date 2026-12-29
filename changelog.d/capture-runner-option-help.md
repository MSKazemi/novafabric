---
section: Changed
---

- **`nova capture --help` and the capture form say where the runner options are listed.** The help of
  `--runner-option` gives one Docker example; it now names
  [`docs/operator-guide.md`](docs/operator-guide.md), which lists the keys each runner reads. In the
  dashboard, the `nova capture` form has fields for four Docker options only; the hint under
  `--runner` now says so and points to `nova capture --help` and the guide.
