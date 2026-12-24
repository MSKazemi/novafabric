---
section: Fixed
---

- **A deployment label no longer resolves to an unregistered version, and a prompt whose stored
  content no longer matches its hash is refused.** After `nova unregister`, `nova label get` and
  reference resolution used to report the removed version with its content hash; they now fail
  until the label is moved (`nova label set` or `propose-move`). `nova prompt get`, `diff`,
  `compose`, re-registering the same content and reference resolution now recompute the prompt's
  `content_hash`. `nova prompt list` and `history` print the recorded hash without recomputing it.
  Prompts that releases before 0.112.0 registered with `NaN` or `Infinity` in `--config` (stored as
  `null`) are still served, as are integer or `None` mapping keys passed through the Python API.
