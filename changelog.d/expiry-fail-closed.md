---
section: Fixed
---

- **An expiry that cannot be read plainly no longer passes.** A mandate reconciliation whose
  expiry and charge time cannot be compared (only one has a UTC offset, or one is unreadable)
  is no longer `reconciled: true`. A pending protected-label move compares `expires_at` as an
  instant; one without an offset, or unreadable, is expired, and `propose_move` refuses it.
  A stored login token whose expiry has no offset or is unreadable is refreshed or not used,
  where the first crashed and the second was sent.
- **The analytics window honours the time and offset of `until`.** A bare date still covers
  its whole day.
