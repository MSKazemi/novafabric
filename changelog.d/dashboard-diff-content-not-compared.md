---
section: Fixed
---

- **The dashboard no longer shows a call as unchanged when its content could not be compared.** For
  capsules that keep keyed digests in place of content, a pair the diff engine could not compare
  (a digest from another installation, or no digest) read `Unchanged` in the aligned comparison and
  `no changes` in the structural diff. It now reads `Content not compared` with the reason, stays
  visible, can be reached from the keyboard, and the first divergence says when an earlier call may
  differ. A difference found through the digests is named `content`.
