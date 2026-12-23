---
section: Fixed
---

- **Experimental:** `nova hitl acted-as` now reports `expired_at_turn` when a grant above the bound
  delegation hop had expired at the turn, not only the bound hop itself.
- **Experimental:** an override recorded on a human turn must name that turn's author. `record_override`
  refuses another one and `nova hitl override list` exits 1 on a stored one.
