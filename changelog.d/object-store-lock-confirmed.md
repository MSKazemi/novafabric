---
section: Fixed
---

- **Object capsule store (experimental): a capsule is committed only when its retention lock is
  confirmed.** `put_capsule` reused an object that was already stored after checking its bytes, not
  its lock, and did not look at what an upload reported about its lock. Now `put_capsule` raises
  `WormPolicyViolation` and commits nothing when the capsule or its seal is uploaded with
  `lock_verified=False`, or is already stored without a lock that is in force and lasts for the
  configured retention from when it was stored. A WAL drain leaves such a row pending.
  Adapters that report no locks (in-memory, and custom adapters that do not override the new
  `WormAdapter.confirm_lock`) behave as before; a custom adapter that locks objects must override
  it, and one that wraps another adapter must pass the call on.

  Before you upgrade: on Azure Blob, a container-level immutability policy does not show on a blob,
  so such a setup now refuses every `put_capsule`; the blob itself must show a `Locked` policy.
  Storing the same bytes again is refused when the stored object's lock has expired, or is shorter
  than the retention now configured.
