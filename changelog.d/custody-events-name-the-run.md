---
section: Fixed
---

- **A custody block binds only audit entries known to be about its run.** `nova evidence
  bind-custody` took every entry filed under the capsule's folder name, and two runs can have
  had the same folder name. `capsule.rewrite` entries and the policy decision of `nova evidence
  bundle` now record the `run_id`, and a block binds the entries of that run. An entry that
  names no run is listed under the new, optional `unattributed_events` and in a note, not bound.
  `nova evidence check-admissibility` now also accepts the custody events of a bundle made from
  a renamed capsule.

  **Older releases** do not accept a block that has `unattributed_events`: there
  `nova evidence check-admissibility` answers `incomplete` (exit `3`). Check it with this release.

  **Blocks already written** still pass, with a note when they were bound by a folder name that
  is not the run id. A custody block bound by a release up to 0.122.0 may hold an event of
  another run whose folder had the same name, for example an export policy decision; bind the
  capsule again to replace it. A block with an event that names another run does not pass. For a
  renamed capsule, entries that earlier releases filed under the folder name are unattributed, so
  a new block can read `requires-foundation` where the old one read `self-authenticating`.
