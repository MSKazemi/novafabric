---
section: Fixed
---

- **Object capsule store (experimental): a capsule is committed only when its retention lock is
  confirmed.** `put_capsule` reused an object that was already stored after checking its bytes, not
  its lock, and did not look at what an upload reported about its lock. Now `put_capsule` raises
  `WormPolicyViolation` and commits nothing when the capsule or its seal is uploaded with
  `lock_verified=False`, or is already stored without a lock that is in force and lasts for the
  configured retention from when it was stored. A WAL drain leaves such a row pending.
  A pending WAL row also stays pending if `retention_days` was raised after the upload, or the
  lock expired before the drain; extending the lock, or lowering `retention_days` again,
  resolves it.
  Adapters that report no locks (in-memory, and custom adapters that do not override the new
  `WormAdapter.confirm_lock`) behave as before; a custom adapter that locks objects must override
  it, and one that wraps another adapter must pass the call on.

  **Before you upgrade, if you use Azure Blob with a container-level immutability policy:** that
  policy does not show on a blob, so you must now pass `container_policy_retention=True` to
  `AzureWormAdapter` (or `make_adapter("azure_blob", …)`), or every `put_capsule` is refused. With
  the flag a blob that shows no policy of its own is accepted without per-object verification: the
  container's policy is not read, results keep `lock_verified: false` (with the new
  `WormPutResult.accepted_unverified`) and each object is logged as not verified. A failed read, or
  a blob policy that is not `Locked` or ends too soon, is still refused.
  Storing the same bytes again is refused when the stored object's lock has expired, or is shorter
  than the retention now configured.
