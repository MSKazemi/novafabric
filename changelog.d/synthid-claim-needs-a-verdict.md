---
section: Fixed
---
- **A SynthID-presence claim is read only when it states true or false.** A claim with no
  `present` value was read as "not present" and the text `"false"` as "present"; both now
  count as no claim, and a malformed manifest no longer raises.
