---
section: Fixed
---

- **`nova run show` no longer presents a sealed capsule's parent and role as fact when its seal does
  not cover them.** They come from `capsule.json`, which a seal vouches for only when its digests name
  the file and the bytes still match. A sealed capsule where that does not hold (edited since sealing,
  added after it, or a seal that does not verify) is marked `(unverified)`, and `--output json` adds
  `membership_verified` (`true`, `false`, or `null` for an unsealed capsule, which is read as before).
  The check verifies one seal per capsule shown, so a tree of sealed capsules takes longer to print.
