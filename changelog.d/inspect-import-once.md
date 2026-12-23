---
section: Fixed
---

- **`nova eval import-inspect` refuses a second import into one capsule.** It replaced the first
  import's record (`extensions/org.inspect/import.json`) while keeping both sets of scores. It now
  exits 2 and writes nothing; import each log into its own capsule.
