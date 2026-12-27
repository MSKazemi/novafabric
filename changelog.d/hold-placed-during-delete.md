---
section: Fixed
---

- **A legal hold placed while a delete or purge was running no longer reports success for a capsule
  that is then removed.** `nova capsule delete`, the `nova retention apply` purge, the delete routes
  of `nova server` and `nova serve` and the run-index delete now read the holds again right before
  they remove, under a lock that hold placement takes too. A hold placed after their checks refuses
  the delete; `nova hold create` and `POST /api/holds` wait for a removal that has started and say
  that they did (`waited_for_delete` in the `hold.create` audit entry). A delete that cannot take the
  lock removes nothing. The lock files are `.delete.lock` and `.delete-gate.lock`, in every place a
  delete reads holds from (`$NOVAFABRIC_HOME/registries`, `./.novafabric/registries`, and
  `registries` beside the capsule store, which a delete may create); every user that deletes or
  places holds there must be able to open them. There is no lock on Windows. Stop running servers
  and sweeps when you upgrade: an older process does not take the lock.
