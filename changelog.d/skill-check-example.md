---
section: Added
---

- **`examples/skill-check` shows an agent that checks a skill file before it follows it**
  (experimental). It stops when an instruction was hidden in the file after registration, or when the
  label moved to another version, and it acts only on what the user names. `record.skill` says the
  file equals the registered text, not that the text is safe: the docs now state that NovaFabric does
  not search a skill for hidden instructions.
