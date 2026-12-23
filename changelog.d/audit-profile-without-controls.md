---
section: Fixed
---

- **An audit profile with no controls is now refused.** A custom profile whose `controls`
  list was missing, empty or misspelled loaded, and `nova audit map` and `nova audit report`
  checked nothing while `audit map` exited 0. Loading it is now a profile validation error.
