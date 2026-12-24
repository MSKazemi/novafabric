---
section: Fixed
---

- **`nova seal verify` names the proposal that it cannot read** (works today). A signed proposal that is not a JSON
  object, or has no readable `timestamp`, blocks its capsule even when a later proposal is approved, but the message did
  not say which of the stored proposals it was. The message, also that of the verify routes of `nova serve` and
  `nova server`, now names it, and says whether the unreadable time is in the proposal or in its approval. When two
  proposals of a capsule were signed with the same time, the one without an approval now decides; before, the random
  proposal id did, so the check could pass on the approval of the other one.
