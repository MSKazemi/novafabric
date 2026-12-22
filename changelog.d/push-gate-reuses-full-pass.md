---
section: Changed
---

- **The push gate reuses a full pass for identical files.** A maintainer push from a second git that
  shares this working tree (a superset of the published files) no longer reruns the whole fast suite
  when every published file is byte-identical to a tree that already passed it in full. The gate digests
  the published files alone, with the published repository's own ignore rules, and looks the digest up
  in a local record of full passes; any difference falls back to the normal gate. Changed files outside
  the published set still get their own tier.
