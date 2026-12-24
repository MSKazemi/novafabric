---
section: Fixed
---

- **Ray actor methods accept `nova_context`** (experimental): calling an actor method decorated with
  `capture_task` as `.remote(..., nova_context=...)` failed with a `TypeError`. Tasks were not
  affected. Options set with `ray.method(...)` above `capture_task`, such as `num_returns`, were
  ignored and now apply. Checked with Ray 2.61.0. `capture_task` no longer sets `__wrapped__` on the
  function it returns.
